"""Short-lived stateless continuation. Never include the uploaded file."""

from django.core import signing


def pack(scope, vector, category, filters):
    return signing.dumps(
        [vector, category, filters], salt="photo." + scope, compress=True
    )


def unpack(scope, token):
    return signing.loads(token, salt="photo." + scope, max_age=600)
