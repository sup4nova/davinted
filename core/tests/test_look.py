from PIL import Image, ImageEnhance, ImageStat

from autolister.config import LookCfg
from autolister.intake.derive import derive
from autolister.intake.look import normalize
from autolister.intake.manifest import inspect

from .conftest import make_photo

CFG = LookCfg()


def solid(rgb, size=(64, 64)):
    return Image.new("RGB", size, rgb)


def mean(im):
    return ImageStat.Stat(im).mean


def v_mean(im):
    return ImageStat.Stat(im.convert("HSV").getchannel("V")).mean[0]


def test_blue_cast_on_neutral_pixels_is_removed_and_dim_photo_brightened():
    before = solid((100, 105, 115))
    r, g, b = mean(normalize(before, CFG))
    assert max(r, g, b) - min(r, g, b) <= 4          # was 15 apart
    assert (r + g + b) / 3 > sum(mean(before)) / 3   # brighter


def test_saturated_colour_keeps_its_hue_and_proportions():
    r, g, b = mean(normalize(solid((200, 30, 30)), CFG))
    assert abs(g - b) <= 2 and 5.0 < r / g < 8.0     # 200:30 = 6.7, kept (no white balance on a red frame)


def test_bright_white_is_not_darkened():
    assert min(mean(normalize(solid((245, 245, 245)), CFG))) >= 240


def test_two_exposures_of_the_same_scene_end_up_closer():
    scene = Image.merge("RGB", (Image.linear_gradient("L").resize((64, 64)),) * 3)
    dark = ImageEnhance.Brightness(scene).enhance(0.6)
    gap_before = abs(v_mean(scene) - v_mean(dark))
    gap_after = abs(v_mean(normalize(scene, CFG)) - v_mean(normalize(dark, CFG)))
    assert gap_after < gap_before * 0.8


def test_correction_is_capped():
    strong = solid((60, 100, 160))                   # far too blue, but this is also "colour": must not be neutralised
    r, _, b = mean(normalize(strong, CFG))
    assert b > r * 1.5


def test_derive_with_look_still_strips_exif_and_leaves_the_original_alone(tmp_path):
    src = make_photo(tmp_path / "p.jpg", size=(2400, 1200), color=(90, 95, 110))
    raw = src.read_bytes()
    up, small = derive(inspect(src), tmp_path / "d", upload_max_px=1600, llm_max_px=512, llm_quality=70, look=LookCfg(reframe=False))
    assert src.read_bytes() == raw
    for path, longest in ((up, 1600), (small, 512)):
        with Image.open(path) as im:
            assert max(im.size) == longest and len(im.getexif()) == 0
    with Image.open(up) as im:
        assert sum(mean(im)) / 3 > 100               # was ~98: brightened


def test_look_can_be_turned_off(tmp_path):
    src = make_photo(tmp_path / "p.jpg", size=(800, 600), color=(90, 95, 110))
    up, _ = derive(inspect(src), tmp_path / "d", upload_max_px=1600, llm_max_px=512, llm_quality=70,
                   look=LookCfg(enabled=False))
    ref, _ = derive(inspect(src), tmp_path / "r", upload_max_px=1600, llm_max_px=512, llm_quality=70)
    assert up.read_bytes() == ref.read_bytes()


def _worn_on_yellow_wall():
    im = Image.new("RGB", (120, 160), (200, 170, 70))              # yellow wall
    im.paste(Image.new("RGB", (50, 100), (150, 150, 150)), (35, 30))  # grey garment in the middle
    return im


def test_yellow_wall_is_left_alone_by_default_and_garment_stays_neutral():
    out = normalize(_worn_on_yellow_wall(), CFG)
    r, g, b = out.getpixel((60, 80))
    assert abs(r - b) <= 6 and abs(r - g) <= 6        # the grey garment is not tinted blue
    assert out.getpixel((5, 5))[0] > out.getpixel((5, 5))[2] * 1.8   # the wall is still yellow


def test_backdrop_cast_removal_is_opt_in():
    soft = normalize(_worn_on_yellow_wall(), LookCfg(bg_wb_strength=0.8))
    plain = normalize(_worn_on_yellow_wall(), CFG)
    ratio = lambda im, xy: im.getpixel(xy)[0] / im.getpixel(xy)[2]
    assert ratio(soft, (5, 5)) < ratio(plain, (5, 5))              # less yellow wall...
    assert ratio(soft, (60, 80)) < ratio(plain, (60, 80))          # ...at the price of a bluer garment


def test_dim_photos_end_up_with_a_common_backdrop_brightness():
    def shot(factor):
        im = Image.new("RGB", (120, 160), (200, 190, 160))          # beige carpet
        im.paste(Image.new("RGB", (50, 100), (40, 40, 45)), (35, 30))  # black garment
        return ImageEnhance.Brightness(im).enhance(factor)
    bg = lambda im: ImageStat.Stat(normalize(im, CFG).convert("HSV").getchannel("V").crop((0, 0, 120, 12))).mean[0]
    dim, bright = bg(shot(0.5)), bg(shot(1.0))
    assert abs(dim - bright) < abs(0.5 * 200 - 200) * 0.5     # far closer than the original gap
    garment = normalize(shot(1.0), CFG).getpixel((60, 80))
    assert max(garment) < 90                                  # the black garment stays black


def test_reframe_gives_one_shape_and_drops_the_clutter(tmp_path):
    from PIL import ImageDraw

    from autolister.intake.crop import reframe

    im = Image.new("RGB", (1200, 900), (200, 185, 160))
    d = ImageDraw.Draw(im)
    d.rectangle((400, 200, 800, 700), fill=(200, 20, 30))      # the garment
    d.rectangle((20, 20, 160, 140), fill=(10, 120, 120))       # a cushion in the corner
    out = reframe(im)
    assert abs(out.width / out.height - 0.75) < 0.01
    assert out.getpixel((10, 10))[0] > 150 and out.getpixel((10, 10))[1] > 150   # no teal left
    assert out.getpixel((out.width // 2, out.height // 2))[0] > 150 and out.getpixel((out.width // 2, out.height // 2))[1] < 60
