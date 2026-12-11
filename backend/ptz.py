"""Bounded, single-axis PTZ commands for TP-LINK cameras."""
from .common import APIError, camera_source

DIRECTIONS = {'left': (-1, 0), 'right': (1, 0), 'up': (0, 1), 'down': (0, -1)}


def control_ptz(store, channel, operation, value):
    if operation == 'move':
        direction = value.get('direction')
        degrees = value.get('degrees')
        if not isinstance(direction, str) or direction not in DIRECTIONS:
            raise APIError('请选择上、下、左或右')
        if type(degrees) is not int or not 1 <= degrees <= 30:
            raise APIError('每次转动角度应为 1–30 度的整数')
        pan, tilt = DIRECTIONS[direction]
        angles = {'angle_pan': str(pan * degrees), 'angle_tilt': str(tilt * degrees)}

    _, account = camera_source(store, channel)
    try:
        from scripts import tplink_sd as device
    except ImportError:
        raise APIError('云台控制依赖缺失，请运行 ./setup.sh 检查', 503) from None
    try:
        with device.requests.Session() as http:
            http.trust_env = False
            endpoint = device.login(http, *account)
            status = device.action(http, endpoint, 'ptz', 'get_ptz_status', {})['ptz']['status']
            moving = any(status[key] != 'idle' for key in ('status_pan', 'status_tilt'))
            if operation == 'status':
                return {'moving': moving, 'pan': float(status['position_pan']), 'tilt': float(status['position_tilt'])}
            if moving:
                raise APIError('云台正在转动，请稍后重试', 409)
            device.action(http, endpoint, 'ptz', 'angle_relative_move', angles)
            return {'accepted': True}
    except APIError:
        raise
    except Exception as error:
        # Network exceptions can include the authenticated URL.
        if type(error) is ValueError and '设备错误码' in str(error):
            raise APIError(f'云台请求失败，{error}', 409) from None
        raise APIError('云台连接失败，请确认设备支持云台控制且账号可用', 502) from None
