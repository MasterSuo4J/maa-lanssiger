"""Fate page restoration around the existing global hamburger service."""
from shared.refill import CommonStaminaUI
from .engine import FateError


class FateStaminaUI(CommonStaminaUI):
    def __init__(self, port):
        # A distinct context avoids loading MOD-01-07 (Temple) selectors.
        super().__init__(port.nav, "MOD-07", inventory_only=True)
        self.port = port
        self.profile["selectors"]["home_stamina"] = dict(
            recognition="OCR", roi=[310, 0, 150, 50],
            expected=[r"^\d+/150$"], threshold=.9)
        self.profile["selectors"]["home_stamina_plus"] = dict(
            recognition="OCR", roi=[0, 0, 1280, 720],
            expected=[r"^\+$"], threshold=.9)

    def home_plus(self, image):
        self.require("home_stamina", image)
        # Full-frame OCR separates the tiny plus; the cropped header merges
        # it with the count. Restrict the actual action to its observed area.
        rec = self.recognition("home_stamina_plus", image)
        boxes = [tuple(h.box) for h in rec.filtered_results if
                 420 <= h.box[0] < h.box[0]+h.box[2] <= 460 and
                 0 <= h.box[1] < h.box[1]+h.box[3] <= 50] if rec and rec.hit else []
        if len(boxes) != 1:
            raise FateError("refill_home_plus_unverified")
        return boxes[0]

    def reopen_after_gain(self, image):
        if self.stamina_menu_visible(image):
            return
        self.open_inventory_menu()

    def open_inventory_menu(self):
        # The Fate page has no stamina plus. Return through recognized backs
        # and use its current plus; never dispatch a sweep to reopen.
        state = self.port.return_main()
        if state != "home":
            self.nav.ensure_state("home")
        image = self.frame("fate-home-stamina")
        if self.nav.recognize(image) != "home":
            raise FateError("refill_home_changed")
        box = self.home_plus(image)
        image = self.frame("fate-home-stamina-confirm")
        if self.nav.recognize(image) != "home":
            raise FateError("refill_home_changed")
        fresh = self.home_plus(image)
        if any(abs(a-b) > 4 for a, b in zip(box, fresh)):
            raise FateError("refill_home_stamina_unstable")
        self.port.click(fresh, "open-home-stamina")
        self.port.wait_for("home-stamina-menu", self.stamina_menu_visible)
