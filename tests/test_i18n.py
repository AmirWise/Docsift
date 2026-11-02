from docsift import i18n
from docsift.settings import Settings


def test_translations_exist_for_all_keys():
    en_keys = set(i18n.TRANSLATIONS["en"].keys())
    fa_keys = set(i18n.TRANSLATIONS["fa"].keys())
    assert en_keys == fa_keys, f"Missing in fa: {en_keys - fa_keys}, missing in en: {fa_keys - en_keys}"


def test_language_switch():
    i18n.set_language("fa")
    assert i18n.get_language() == "fa"
    assert i18n.is_rtl() is True
    assert i18n.tr("settings_btn") == "تنظیمات"

    i18n.set_language("en")
    assert i18n.get_language() == "en"
    assert i18n.is_rtl() is False
    assert i18n.tr("settings_btn") == "Settings"


def test_settings_language_defaults_and_persistence(tmp_path):
    s = Settings()
    assert s.language == "en"
    assert s.rtl is False

    s.language = "fa"
    s.rtl = True
    p = tmp_path / "settings.json"
    s.save(p)

    loaded = Settings.load(p)
    assert loaded.language == "fa"
    assert loaded.rtl is True


def test_formatting_strings():
    i18n.set_language("en")
    assert i18n.tr("matches_count", total=3, plural="es") == "3 matches"
    assert i18n.tr("matches_count", total=1, plural="") == "1 match"

    i18n.set_language("fa")
    assert i18n.tr("matches_count", total=3, plural="es") == "3 نتیجه"
