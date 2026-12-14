"""Arena +3 quick battles until an observed insufficient-ticket response."""


class ArenaError(RuntimeError):
    pass


def plus_three_button(rows, buttons):
    """Bind the unique +3 label to the button below in that same column."""
    targets = [box for text, box in rows if text.replace(' ', '') == '+3']
    if len(targets) != 1:
        raise ArenaError('plus_three_missing_or_ambiguous')
    x, y, w, h = targets[0]
    matches = [b for b in buttons if 0 < b[1]-(y+h) < 120
               and b[0] <= x+w/2 <= b[0]+b[2]]
    if len(matches) != 1:
        raise ArenaError('plus_three_challenge_missing_or_ambiguous')
    return matches[0]


class ArenaEngine:
    def __init__(self, port, mode='execute'):
        if mode not in ('execute', 'preview'):
            raise ValueError('invalid_mode')
        self.port, self.mode = port, mode
        self.attempts = self.completed = self.results = self.chests = self.rejected = 0
        self.uncertain = self.exhausted = False

    def finish(self, status, reason, final_state):
        result = dict(task_id='MOD-05', status=status, reason=reason, final_state=final_state,
                      quick_battles=self.completed, result_pages_seen=self.results,
                      chest_pages_seen=self.chests, consumption_input_attempts=self.attempts,
                      rejected_input_attempts=self.rejected, tickets_exhausted=self.exhausted,
                      outcome_uncertain=self.uncertain, verification_basis='arena_settlement_and_ticket_notice')
        self.port.record('finished', **result)
        return result

    def run(self):
        try:
            self.port.return_main()
            self.port.enter_list()
            if self.mode == 'preview':
                self.port.target_button()
                return self.finish('previewed', 'preview_no_consumption', self.port.return_main())
            while True:
                self.port.check_stop()
                self.port.open_target()

                def before_input():
                    self.attempts += 1
                    self.uncertain = True
                    self.port.record('quick_input_attempt', attempt=self.attempts)

                outcome = self.port.quick_battle(before_input)
                if outcome == 'insufficient':
                    self.exhausted = True
                    self.rejected += 1
                    self.uncertain = False
                    self.port.record('ticket_notice_verified', rejected_attempt=self.attempts)
                    self.port.close_menu()
                    final = self.port.return_main()
                    return self.finish('completed' if self.completed else 'skipped', 'arena_tickets_exhausted', final)
                if outcome not in ('settlement', 'chest'):
                    raise ArenaError('quick_result_unknown')
                # Only a new result after this attempt establishes completion.
                # Extra chest panels and duplicate frames never add battles.
                self.results += 1
                self.uncertain = False
                self.port.record('quick_result_seen', attempt=self.attempts, kind=outcome)
                self.chests += self.port.close_results(outcome)
                self.completed += 1
                self.port.record('quick_completed', completed=self.completed)
        except KeyboardInterrupt:
            return self.finish('stopped', 'user_stopped', 'unknown')
        except Exception as error:
            # The shared worker recovers navigation before continuing the next
            # task. Never retry this unknown consumption or persist a lock.
            return self.finish('failed', str(error), 'unknown')
