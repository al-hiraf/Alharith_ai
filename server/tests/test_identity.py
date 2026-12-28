"""هوية رفيق: خط ثمانية في كل الصفحات، والأيقونات المجسّمة موجودة فعلًا لكل اسم تستخدمه الواجهة."""
import re
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "harith" / "static"


def test_every_page_uses_thmanyah():
    for name in ("terms.html", "privacy.html", "download.html", "fonts.html", "style.css"):
        assert "thmanyah_sans_regular.woff2" in (STATIC / name).read_text(encoding="utf-8"), name
    from harith.business import report_html
    from harith.web import PAGE_FONT
    assert "Thmanyah" in PAGE_FONT and "font-family:Thmanyah" in report_html("تقرير", [])


def test_all_3d_icons_exist():
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    block = js[js.index("const PAGE_3D"):js.index("const navIcon")]
    names = set(re.findall(r":\s*'([a-z]+)'", block)) | set(re.findall(r"/,\s*'([a-z]+)'\]", block)) | {"mic", "prayer", "mark"}
    assert len(names) > 15
    missing = [n for n in names if not (STATIC / "icons3d" / f"{n}.webp").exists()]
    assert not missing, missing
