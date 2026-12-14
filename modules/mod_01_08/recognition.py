"""OCR and swipe geometry for the Law dungeon."""
from maa.pipeline import JOCR


LIST_SWIPE = (650, 565, 650, 245, 500)
STAGE_SWIPE = (250, 575, 250, 245, 500)
STAGE_RESET = (250, 245, 250, 575, 500)


def raw_ocr(nav, image, roi, label):
    detail = nav.wait(nav.tasker.post_recognition(
        "OCR", JOCR(roi=tuple(roi), threshold=0.2), image),
        "MOD_01_08_" + label).get()
    reco = detail.nodes[0].recognition if detail and detail.nodes else None
    return [dict(text=getattr(item, "text", ""), box=list(item.box))
            for item in (reco.filtered_results if reco and reco.hit else [])]
