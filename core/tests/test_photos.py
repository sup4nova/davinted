from datetime import datetime

from PIL import Image

from autolister.intake.contact_sheet import plan_sheets, render_sheet
from autolister.intake.derive import derive
from autolister.intake.manifest import capture_order, inspect, photo_id, scan_folder

from .conftest import make_photo


def test_photo_id_depends_on_content_not_name(tmp_path):
    a = make_photo(tmp_path / "a.jpg", mark=3)
    b = tmp_path / "renamed.jpg"
    b.write_bytes(a.read_bytes())
    assert inspect(a).id == inspect(b).id == photo_id(inspect(a).sha256)


def test_derivatives_drop_exif_and_gps_and_apply_orientation(tmp_path):
    src = make_photo(tmp_path / "p.jpg", size=(2400, 1200), orientation=6, taken_at=datetime(2026, 1, 2, 3, 4, 5))
    rec = inspect(src)
    assert rec.taken_at == datetime(2026, 1, 2, 3, 4, 5)
    up, small = derive(rec, tmp_path / "d", upload_max_px=1600, llm_max_px=512, llm_quality=70)
    for path, longest in ((up, 1600), (small, 512)):
        with Image.open(path) as im:
            assert max(im.size) == longest
            assert im.width < im.height  # orientation 6 = rotated 90°: portrait after transpose
            assert len(im.getexif()) == 0
            assert "exif" not in im.info and "xmp" not in im.info


def test_unreadable_photo_is_kept_with_its_error(tmp_path):
    make_photo(tmp_path / "ok.jpg")
    (tmp_path / "broken.jpg").write_bytes(b"\xff\xd8\xff\xe0 not really a jpeg")
    half = tmp_path / "half.jpg"
    half.write_bytes(make_photo(tmp_path / "x" / "full.jpg").read_bytes()[:4000])
    (tmp_path / "notes.txt").write_text("taille: M", encoding="utf-8")
    (tmp_path / "facture.pdf").write_bytes(b"%PDF")
    scan = scan_folder(tmp_path)
    by_name = {r.path.name: r for r in scan.photos}
    assert by_name["ok.jpg"].readable
    assert by_name["broken.jpg"].error and by_name["half.jpg"].error
    assert scan.notes_text == "taille: M" and scan.other_files == ["facture.pdf"]


def test_heic_is_read(tmp_path):
    import pillow_heif

    p = tmp_path / "phone.heic"
    try:
        pillow_heif.from_pillow(Image.new("RGB", (64, 48), "blue")).save(p)
    except Exception:  # noqa: BLE001 - encoder not available on this machine
        import pytest

        pytest.skip("no HEIF encoder")
    rec = inspect(p)
    assert rec.readable and (rec.width, rec.height) == (64, 48)


def test_sheets_cut_at_the_longest_pause():
    t0 = datetime(2026, 5, 1, 10, 0, 0)
    times = []
    for item, count in enumerate([7, 6, 6, 5]):  # 4 items, 24 photos, 10 min pause between items
        for k in range(count):
            times.append(t0.replace(minute=item * 10, second=k * 5))
    times += [t0.replace(hour=11, second=k) for k in range(6)]  # 30 photos in all
    sheets = plan_sheets(times, 24)
    assert [len(r) for r in sheets] == [24, 6]
    sheets = plan_sheets(times[:7 + 6 + 6 + 5 + 3], 22)  # window ends inside item 4: cut before it
    assert sheets[0] == range(19)


def test_sheets_without_times_cut_at_size():
    assert [len(r) for r in plan_sheets([None] * 50, 24)] == [24, 24, 2]


def test_capture_order_puts_unknown_times_last(tmp_path):
    a = inspect(make_photo(tmp_path / "b.jpg", taken_at=datetime(2026, 1, 1, 10), mark=1))
    b = inspect(make_photo(tmp_path / "a.jpg", taken_at=datetime(2026, 1, 1, 9), mark=2))
    c = inspect(make_photo(tmp_path / "0.jpg", gps=False, mark=4))
    assert [r.path.name for r in capture_order([a, b, c])] == ["a.jpg", "b.jpg", "0.jpg"]


def test_render_sheet_grid(tmp_path):
    paths = [make_photo(tmp_path / f"{i}.jpg", size=(300, 200), mark=i) for i in range(10)]
    sheet = render_sheet(paths)
    assert sheet.width >= 4 * 200 and sheet.height > 0


def test_rotation_turns_the_derived_copies_clockwise_and_leaves_the_original(tmp_path):
    src = make_photo(tmp_path / "flat.jpg", size=(2400, 1200), gps=False)
    raw = src.read_bytes()
    rec = inspect(src)
    for deg, portrait in ((0, False), (90, True), (180, False), (270, True)):
        up, _ = derive(rec, tmp_path / f"d{deg}", upload_max_px=1600, llm_max_px=512, llm_quality=70, rotation=deg)
        with Image.open(up) as im:
            assert (im.height > im.width) is portrait and max(im.size) == 1600
    assert src.read_bytes() == raw
    # a marked corner shows the direction: top-left red pixel block goes to the top-right after 90 deg clockwise
    im = Image.new("RGB", (40, 20), "white")
    im.paste(Image.new("RGB", (4, 4), (255, 0, 0)), (0, 0))
    mark = tmp_path / "mark.png"
    im.save(mark)
    up, _ = derive(inspect(mark), tmp_path / "m", upload_max_px=1600, llm_max_px=512, llm_quality=95, rotation=90)
    with Image.open(up) as out:
        r, g, b = out.getpixel((out.width - 3, 2))
        assert r > 200 and g < 80 and b < 80
