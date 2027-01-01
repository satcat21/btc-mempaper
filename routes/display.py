"""Display driver installation and display state.
"""
from flask import jsonify
from flask import request
from utils.service_control import restart_service
from utils.errors import safe_error
from utils.route_group import RouteGroup, signed_in
import os
import threading
import traceback

routes = RouteGroup()
register = routes.register


@routes.route('/api/display/install-drivers', methods=['POST'])
@signed_in
def install_display_drivers(self):
    """Install display drivers for the configured device."""
    try:
        data = request.json or {}
        device_id = data.get('device_id', '').strip()
        if not device_id:
            return jsonify({'success': False, 'message': 'No device_id specified'}), 400

        from tools.configure_display import (
            DEVICE_CONFIGS, DRIVER_DOWNLOADS, _drivers_missing, install_drivers
        )

        if device_id not in DEVICE_CONFIGS:
            return jsonify({'success': False, 'message': f'Unknown device: {device_id}'}), 400

        # Check if this device needs downloadable drivers
        if device_id not in DRIVER_DOWNLOADS:
            return jsonify({
                'success': True,
                'message': 'No driver download required for this device',
                'installed': False,
                'restart_required': False
            })

        missing = _drivers_missing(device_id)
        if not missing:
            # Drivers already on disk — nothing to do. The display worker
            # (subprocess) manages its own module state; importing
            # waveshare_display here would trigger SPI init in the Flask
            # process and contend with the worker, so we don't do that.
            return jsonify({
                'success': True,
                'message': 'Drivers already installed',
                'installed': False,
                'restart_required': False
            })

        print(f"📦 Installing display drivers for {device_id}...")
        ok = install_drivers(device_id)

        if ok:
            print(f"✅ Display drivers installed for {device_id}")

            # SPI must be enabled for the hardware to work
            spi_missing = not os.path.exists('/dev/spidev0.0')
            if spi_missing:
                print("⚠️ SPI interface not enabled — /dev/spidev0.0 missing.")
                print("   Enable it: sudo raspi-config nonint do_spi 0 && sudo reboot")
                return jsonify({
                    'success': True,
                    'message': (
                        f'Drivers installed for {DEVICE_CONFIGS[device_id]["name"]}, '
                        f'but SPI is not enabled. '
                        f'Run: sudo raspi-config nonint do_spi 0 && sudo reboot'
                    ),
                    'installed': True,
                    'restart_required': False,
                    'spi_required': True,
                })

            # Schedule service restart so new drivers are loaded
            threading.Thread(target=restart_service, daemon=True).start()

            return jsonify({
                'success': True,
                'message': f'Drivers installed for {DEVICE_CONFIGS[device_id]["name"]}. Service restarting...',
                'installed': True,
                'restart_required': True,
                'spi_required': False,
            })
        else:
            return jsonify({
                'success': False,
                'message': 'Driver download failed. Check internet connection.'
            }), 500

    except Exception as e:
        print(f"Driver install error: {e}")
        traceback.print_exc()
        return jsonify({'success': False, 'message': safe_error(e)}), 500

# ── Display Status Endpoint ────────────────────────────────


@routes.route('/api/display/status', methods=['GET'])
@signed_in
def get_display_status(self):
    """Return the display state - enabled, disabled or error - and the last error."""
    state = self._display_state()
    err = self._last_display_error
    if not err and state == 'error':
        # After a restart only the persisted error state knows what failed.
        fault = getattr(self, '_display_fault', None) or {}
        err = {'message': fault.get('message', ''), 'timestamp': fault.get('since')}
    if err:
        return jsonify({
            'success': True,
            'error': err['message'],
            'timestamp': err['timestamp'],
            'display_state': state,
            'display_disabled': not self.e_ink_enabled,
        })
    return jsonify({'success': True, 'error': None, 'display_state': state,
                    'display_disabled': not self.e_ink_enabled})
