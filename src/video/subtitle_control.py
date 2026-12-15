"""How a node hands subtitle settings to its video driver (no GStreamer here)."""
from core.logger import log_warning

SUBTITLE_KEYS = frozenset({"subtitles_on", "subtitle_file", "display_subtitles"})


def is_subtitle_only_update(updates: object) -> bool:
    """True when a config_update changes nothing but subtitle settings. Those
    apply to the running player; anything else restarts the node as before."""
    return isinstance(updates, dict) and bool(updates) and set(updates) <= SUBTITLE_KEYS


def attach_subtitles(driver, config, finder) -> None:
    """Tell a driver where subtitle files are, and what the config asks for."""
    if driver is None or not hasattr(driver, "apply_subtitle_config"):
        return
    driver.subtitle_finder = finder
    apply_subtitles(driver, config)


def apply_subtitles(driver, config) -> bool:
    """Apply the subtitle settings of config to the running driver."""
    if driver is None or not hasattr(driver, "apply_subtitle_config"):
        return False
    try:
        driver.apply_subtitle_config(config)
        return True
    except Exception as exc:  # subtitles must never stop the film
        log_warning(f"Subtitles could not be applied: {exc}", component="video")
        return False
