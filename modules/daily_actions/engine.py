"""Device-independent, one-pass workflows for three ordinary daily actions.

The port owns MaaFramework observations and inputs. Completion here describes
the configured actions and return path, never a verified resource delta or a
count of rewards obtained. No historical record can inhibit a new run.
"""


TASK_OPERATIONS = {
    "MOD-06": "friendship_summon",
    "MOD-10": "friends_exchange",
    "MOD-11": "task_rewards",
}


class DailyActionsError(RuntimeError):
    pass


class DailyActionsEngine:
    def __init__(self, port, task_id, mode="execute"):
        if task_id not in TASK_OPERATIONS:
            raise ValueError("unsupported_daily_action_task")
        if mode not in ("preview", "execute"):
            raise ValueError("invalid_mode")
        self.port, self.task_id, self.mode = port, task_id, mode
        self.operation = TASK_OPERATIONS[task_id]
        self.input_actions = []
        self.completed_actions = []
        self.completed_steps = []
        self.active_step = None
        self.pending_action = None

    def _step(self, name, method):
        self.port.check_stop()
        self.active_step = name
        self.port.record("step_started", task_id=self.task_id, step=name)
        value = method()
        self.completed_steps.append(name)
        self.active_step = None
        self.port.record("step_completed", task_id=self.task_id, step=name)
        return value

    def _main(self, name):
        def navigate():
            state = self.port.return_main()
            if state not in ("world", "home"):
                raise DailyActionsError("main_exit_not_observed")
            return state
        return self._step(name, navigate)

    def _action(self, name):
        """Count attempts only when the port is about to dispatch actual input."""
        def execute():
            attempted = False

            def before_input():
                nonlocal attempted
                self.port.check_stop()
                if attempted:
                    raise DailyActionsError("duplicate_action_dispatch:" + name)
                attempted = True
                self.input_actions.append(name)
                self.pending_action = name
                self.port.record("input_attempt", task_id=self.task_id, action=name,
                                 attempt=len(self.input_actions))

            getattr(self.port, name)(before_input)
            if not attempted:
                raise DailyActionsError("action_callback_missing:" + name)
            self.completed_actions.append(name)
            self.pending_action = None

        self._step(name, execute)

    def _uncertain(self):
        # A failed dispatch may have reached the game. The summon and task
        # claim also have an explicitly requested closing step; until it
        # finishes, retain that run's unfinished action, without retrying it.
        if self.pending_action is not None:
            return True
        if self.task_id == "MOD-06":
            return ("summon_once" in self.completed_actions
                    and "finish_summon" not in self.completed_steps)
        if self.task_id == "MOD-11":
            return ("claim_tasks" in self.completed_actions
                    and "close_task_rewards" not in self.completed_steps)
        return False

    def _finish(self, status, reason, final_state):
        result = dict(
            task_id=self.task_id, operation=self.operation, mode=self.mode,
            status=status, reason=reason, final_state=final_state,
            input_attempts=len(self.input_actions),
            input_actions=list(self.input_actions),
            action_attempts={name: self.input_actions.count(name)
                             for name in dict.fromkeys(self.input_actions)},
            completed_actions=list(self.completed_actions),
            completed_steps=list(self.completed_steps),
            active_step=self.active_step, pending_action=self.pending_action,
            outcome_uncertain=self._uncertain(),
            verification_basis="configured_actions_and_return",
        )
        self.port.record("finished", **result)
        return result

    def run(self):
        try:
            self._main("initial_main")
            page = self._step("enter_page", self.port.enter_page)
            if self.task_id == "MOD-06":
                self._step("select_friendship", self.port.select_friendship)
            if self.mode == "preview":
                final = self._main("return_main")
                return self._finish("previewed", "preview_no_business_input", final)

            if self.task_id == "MOD-11" and page == "disabled":
                final = self._main("return_main")
                return self._finish("skipped", "task_claim_button_disabled", final)

            if self.task_id == "MOD-10":
                self._action("gift_all")
                self._action("claim_friends")
            elif self.task_id == "MOD-06":
                self._action("summon_once")
                self._action("activate_orb")
                self._step("finish_summon", self.port.finish_summon)
            else:
                self._action("claim_tasks")
                self._step("close_task_rewards", self.port.close_task_rewards)

            final = self._main("return_main")
            return self._finish("completed", "configured_actions_finished", final)
        except KeyboardInterrupt:
            # Do not navigate or close anything after user stop. The shared
            # session quiesces native jobs and releases the device lease.
            return self._finish("stopped", "user_stopped", "unknown")
        except Exception as error:
            # The queue owns navigation-only recovery. Never repeat an input
            # here and never turn this report into a cross-run execution lock.
            return self._finish("failed", str(error), "unknown")
