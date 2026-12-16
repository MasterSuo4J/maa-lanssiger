"""Verified zero-reward entry path for MOD-01-08, using MaaFramework only."""
from shared.evidence import capture, reference, checkpoint, protect, keep_recent, derived
import re
import time

import cv2
from maa.pipeline import JOCR, JTemplateMatch
from navigation import lower_card_swipes
from runner.clients import is_windows_client

from .recognition import LIST_SWIPE


REWARD_OFFSET = 96
REWARD_HEIGHT = 45
LIST_BOTTOM = 700


def _card(nav, image):
    params = JTemplateMatch(template=["mod_01_08/card_title.png"],
                            roi=(300, 40, 670, 650), threshold=[0.95])
    detail = nav.wait(nav.tasker.post_recognition("TemplateMatch", params, image),
                      "MOD_01_08_CardTitle").get()
    reco = detail.nodes[0].recognition if detail and detail.nodes else None
    hits = reco.filtered_results if reco and reco.hit else []
    if len(hits) > 1:
        raise RuntimeError("card_ambiguous")
    # A visible title at the lower edge can still have its counter clipped.
    # This condition also applies to the fresh frame before entering the card.
    if hits and hits[0].box[1] + REWARD_OFFSET + REWARD_HEIGHT > LIST_BOTTOM:
        return None
    return hits[0] if hits else None


def _reward(nav, image, card):
    y = card.box[1] + REWARD_OFFSET
    if not 0 <= y <= LIST_BOTTOM - REWARD_HEIGHT:
        raise RuntimeError("reward_roi_out_of_frame")
    cropped = derived(nav, cv2.resize(image[y:y + REWARD_HEIGHT, 818:968], (450, 135)), image,
                      (818, y, 150, REWARD_HEIGHT))
    params = JOCR(roi=(0, 0, 450, 135), threshold=0.2)
    detail = nav.wait(nav.tasker.post_recognition("OCR", params, cropped),
                      "MOD_01_08_ListReward").get()
    reco = detail.nodes[0].recognition if detail and detail.nodes else None
    rows = reco.filtered_results if reco and reco.hit else []
    texts = [getattr(row, "text", "").strip() for row in rows]
    nav.record("mod_01_08_list_reward", texts=texts,
               detail=reco.raw_detail if reco else None)
    if texts.count("每日奖励") != 1:
        raise RuntimeError("daily_reward_label_unreadable")
    digits = [re.fullmatch(r"(\d+)/(\d+)", text) for text in texts]
    digits = [match for match in digits if match]
    if len(digits) != 1:
        raise RuntimeError("daily_reward_count_unreadable")
    remaining, maximum = map(int, digits[0].groups())
    if not 0 <= remaining <= maximum or maximum < 1:
        raise RuntimeError("daily_reward_range_invalid")
    return remaining, maximum


def visible_card(nav, capture_frame, label):
    """Reacquire an already located card during PC scroll deceleration."""
    deadline = time.monotonic() + 1.2
    image = capture_frame(label)
    card = _card(nav, image)
    while card is None and is_windows_client(nav) and time.monotonic() < deadline:
        nav.check_stop()
        if nav.recognize(image) != 'secret':
            break
        time.sleep(.08)
        image = capture_frame(label+'-settling')
        if nav.recognize(image) != 'secret':
            break
        card = _card(nav, image)
    return image, card


def locate_card(nav):
    nav.ensure_state("secret")
    swipes = lower_card_swipes(nav, [LIST_SWIPE] * 4)
    for index in range(len(swipes) + 1):
        image = capture(nav, f"card-search-{index}")
        card = _card(nav, image)
        if card:
            break
        if index == len(swipes):
            raise RuntimeError("card_not_found_after_bounded_scroll")
        nav.check_stop()
        nav.verify_environment()
        nav.record("mod_01_08_list_swipe", index=index+1, points=swipes[index])
        nav.wait(nav.controller.post_swipe(*swipes[index]), "MOD_01_08_ListSwipe")
        time.sleep(0.6)
        nav.stable_state("secret")


def run_zero_path(nav):
    locate_card(nav)
    values = []
    for index in range(2):
        image, fresh_card = visible_card(nav, lambda label: capture(nav, label), f"card-reward-{index}")
        if fresh_card is None:
            raise RuntimeError("card_lost_before_reward")
        values.append(_reward(nav, image, fresh_card))
    if values[0] != values[1]:
        raise RuntimeError("daily_reward_unstable")
    checkpoint(nav, 'law_list_reward', count=2)
    nav.stable_state("secret")
    return values[0]
