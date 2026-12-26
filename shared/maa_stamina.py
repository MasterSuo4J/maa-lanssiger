"""MaaFramework UI adapter for the common hamburger menu."""
import json
from pathlib import Path
import re
import time

from runner.clients import WINDOWS_DEVICE_ID
from .stamina import RefillError, StaminaMenu
from .evidence import checkpoint


class MaaStaminaPort:
    def __init__(self, ui):
        self.ui = ui
        self.dismissed_blessing = False
        self.closed_frame = None
        self.closed_evidence = None
        profile = json.loads(Path(__file__).with_name("stamina_profile.json").read_text(encoding="utf-8"))
        ui.profile["selectors"].update(profile["selectors"])
        ui.profile["actions"].update(profile["actions"])
        context=profile.get('contexts',{}).get(str(getattr(ui,'number','')), {})
        ui.profile['selectors'].update(context.get('selectors',{}))
        ui.profile['actions'].update(context.get('actions',{}))
        if getattr(getattr(ui, 'nav', None), 'config', {}).get('address') == WINDOWS_DEVICE_ID:
            ui.profile['selectors']['hamburger_button_quantity']['roi'] = profile['windows_button_quantity_roi']

    def guard(self):
        self.ui.guard()

    def require_menu(self,image):
        for key in ('stamina_title','hamburger_tab','hamburger_one','stamina_close'):
            self.ui.require(key,image)

    def read_stamina_menu(self):
        ui = self.ui
        values = []
        for _ in range(2):
            image = ui.frame("hamburger-menu")
            self.require_menu(image)
            numbers = []
            for key in ("hamburger_inventory", "hamburger_button_quantity", "hamburger_gain"):
                text = ui.text(key, image)
                if not re.fullmatch(r"\d+", text):
                    raise RefillError("hamburger_number_unreadable")
                numbers.append(int(text))
            inventory, button_quantity, gain = numbers
            ui.require("hamburger_quantity", image)
            quantity = button_quantity
            if button_quantity != 1:
                raise RefillError("hamburger_quantity_not_one")
            available=None
            if not getattr(ui,'inventory_only',False):
                stamina = re.fullmatch(ui.profile["available_stamina_pattern"], ui.text("available_stamina", image))
                if not stamina:raise RefillError("stamina_unreadable")
                available=int(stamina.group(1))
            values.append(StaminaMenu(available, inventory, quantity, "hamburger", gain=gain))
        if values[0] != values[1]:
            raise RefillError("hamburger_menu_unstable")
        self.evidence = checkpoint(ui.nav, 'hamburger_inventory', count=2)
        return values[1]

    def use_one_hamburger(self):
        self.require_menu(self.ui.frame('before-hamburger-use'))
        checkpoint(self.ui.nav, 'before_hamburger_use')
        self.ui.action("use_one_hamburger")
        self.restore_menu_after_gain()

    def wait_for_gain(self, *, after_use=False):
        # On Android, poll only after a completed use action. Keep standalone
        # probes single-frame. Windows already waited for its item node.
        windows = getattr(self.ui.nav, 'config', {}).get('address') == WINDOWS_DEVICE_ID
        timeout = 1.5 if windows else (3.0 if after_use else 0)
        deadline = time.monotonic() + timeout
        while True:
            image = self.ui.frame('hamburger-gain')
            try:
                # Never combine partial hits from different animation frames.
                for key in ('hamburger_gain_title','hamburger_gain_item','hamburger_gain_amount'):
                    self.ui.require(key,image)
                return
            except RefillError as error:
                if (str(error) != 'shared_refill_recognition_missing: '+key
                        or time.monotonic() >= deadline):
                    raise
            self.guard()
            time.sleep(.08)

    def restore_menu_after_gain(self):
        """The real item-use result closes the menu; reopening is non-consuming."""
        self.wait_for_gain(after_use=True)
        checkpoint(self.ui.nav, 'hamburger_gain')
        if 'dismiss_hamburger_gain' not in self.ui.profile['actions']:
            raise RefillError('hamburger_gain_dismissal_requires_user_instruction_no_retry')
        self.ui.action('dismiss_hamburger_gain')
        image=self.ui.frame('gain-dismissed')
        if self.ui.recognition('hamburger_gain_title',image).hit:
            raise RefillError('hamburger_gain_not_dismissed_no_retry')
        reopen=getattr(self.ui,'reopen_after_gain',None)
        if reopen:
            reopen(image)
        else:
            self.ui.action('open_stamina_menu')
            self.require_menu(self.ui.frame('reopened-menu'))

    def close_stamina_menu(self):
        self.require_menu(self.ui.frame('before-menu-close'))
        self.ui.action("close_stamina_menu")
        image = self.ui.frame("stamina-menu-closed")
        if self.ui.recognition("stamina_title", image).hit:
            raise RefillError("stamina_menu_did_not_close")
        # Closing the overlay says nothing about the page underneath. The
        # batch owner must classify this frame before choosing its next input.
        self.closed_frame = image
        self.closed_evidence = self.ui.proof
        return image
