"""Shared checks for effective Django and FastAPI runtime settings."""


def mode_errors(app, values):
    errors = []
    flag = values.get('REC_HOME_EXPLORATION_ENABLED')
    if flag not in ('0', '1'):
        errors.append('exploration-mode')
    if app == 'frontend':
        scope = values.get('SCREEN_BEHAVIOR_SCOPE')
        if scope not in ('auto', 'live') or (flag == '1' and scope != 'auto'):
            errors.append('screen-mode')
    return errors
