"""Compatibility entry point for the existing Airflow-only JSON patch command."""
import json
import sys

from image_release import application_patch


def release_patch(app, image):
    return application_patch(app, 'airflow', image)


if __name__ == '__main__':
    try:
        print(json.dumps(release_patch(json.load(sys.stdin), sys.argv[1]), separators=(',', ':')))
    except (KeyError, ValueError, TypeError, IndexError, AttributeError):
        sys.exit('Airflow release rejected. Check the dev source and worker release patch.')
