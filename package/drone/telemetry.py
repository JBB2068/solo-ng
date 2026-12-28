# modules/telemetry.py on the Solo: the three names flash_mgr.py wants from the whole Utility's module.
# (It pauses the telemetry link while it writes the Cube's firmware.)
import cockpit_mgr

mav_client = cockpit_mgr.mav_client


def set_copter_boot_in_progress(flag):
    pass


def set_live_copter_status(flag):
    pass
