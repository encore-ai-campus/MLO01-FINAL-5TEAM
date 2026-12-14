"""Report retry eligibility to the shared scheduler without retrying locally."""


class MissingRecommendationProbe(Exception):
    """No live response check is available on the selected input adapter."""


class RetryableRelationError(RuntimeError):
    """The same pinned relation export can be submitted again."""


def transient_relation_error(phase, error, broken):
    """Only recognize a timeout opening PostgreSQL or a lost server connection."""
    import psycopg

    if phase not in {"connect", "load", "commit"}:
        return False
    seen = set()
    while error is not None:
        if (id(error) in seen or not isinstance(error, psycopg.OperationalError)
                or (error.__cause__ is not None and error.__context__ not in (None, error.__cause__))):
            return False
        seen.add(id(error))
        # psycopg reports only the last address's exception type. A mixed or
        # unrecognised group must not turn a credential failure into a retry.
        if phase == "connect" and "Multiple connection attempts failed." in str(error):
            attempts = str(error).partition("Multiple connection attempts failed. All failures were:")[2]
            lines = attempts.strip().splitlines()
            if (not isinstance(error, psycopg.errors.ConnectionTimeout) or len(lines) < 2
                    or not all(line.startswith("- host: ") and line.endswith(": connection timeout expired")
                               for line in lines)):
                return False
        if isinstance(error, psycopg.errors.ConnectionTimeout):
            if phase != "connect":
                return False
        elif error.sqlstate:
            if error.sqlstate not in {"08006", "08007", "57P01"}:
                return False
        elif phase == "connect" or not broken or str(error).strip().partition("\n")[0] not in {
            "the connection is lost",
            "consuming input failed: server closed the connection unexpectedly",
            "server closed the connection unexpectedly",
        }:
            return False
        # A secondary disconnect must not hide a validation, SQL or permission error.
        error = error.__cause__ or error.__context__
    return bool(seen)


def load_verified_export(export):
    import os
    import psycopg
    from ml.rec_model.load_postgres_relations import load_relations

    connection = None
    phase = "connect"
    try:
        with psycopg.connect(os.environ["REC_POSTGRES_DSN"], connect_timeout=10) as connection:
            phase = "load"
            check = load_relations(connection, export)
            phase = "commit"
        return check
    except psycopg.Error as error:
        if transient_relation_error(phase, error, connection is not None and connection.broken):
            raise RetryableRelationError(f"PostgreSQL connection lost during relation {phase}") from None
        raise


def _stop_without_retry(stage, error):
    # Keep worker imports usable outside the Airflow task runtime.
    from airflow.sdk.exceptions import AirflowFailException

    raise AirflowFailException(f"{stage} stopped ({type(error).__name__})") from None


def run_relation_task(worker, context, selected):
    try:
        return worker.build_relations(context, selected)
    except RetryableRelationError:
        raise
    except Exception as error:
        _stop_without_retry("Relation import", error)


def _registration_timeout(error):
    """Recognize the driver and MLflow timeout forms used by registration."""
    import psycopg

    if type(error) is psycopg.errors.ConnectionTimeout:
        # psycopg 3.3 groups multiple addresses under the final exception's type.
        # Reject the entire multiline group, which may include an auth failure.
        return error.__cause__ is None and error.__context__ is None and "\n" not in str(error)
    if error.__cause__ is None:
        return False

    from mlflow.exceptions import MlflowException
    from requests.exceptions import ConnectTimeout, ReadTimeout
    from urllib3.exceptions import ConnectTimeoutError, MaxRetryError, ReadTimeoutError

    # MLflow raises its generic exception *from* a requests timeout. REST error
    # responses and untyped transport errors do not establish a timeout.
    cause = error.__cause__
    if (type(error) is not MlflowException or error.error_code != "INTERNAL_ERROR"
            or type(cause) not in (ConnectTimeout, ReadTimeout) or cause.response is not None
            or error.__context__ not in (None, cause)):
        return False
    seen = set()
    while cause is not None:
        if (id(cause) in seen or type(cause) not in (
                ConnectTimeout, ReadTimeout, MaxRetryError, ConnectTimeoutError, ReadTimeoutError, TimeoutError)):
            return False
        seen.add(id(cause))
        if cause.__cause__ is not None and cause.__context__ not in (None, cause.__cause__):
            return False
        if type(cause) is MaxRetryError and cause.reason is not cause.__cause__:
            return False
        cause = cause.__cause__ or cause.__context__
    return True


def _registration_transport_error(error):
    """An upload timeout cannot excuse a permanent failure recording the run status."""
    from botocore import exceptions as aws
    from urllib3.exceptions import ConnectTimeoutError, ProtocolError, ReadTimeoutError

    seen = set()
    while error is not None:
        if id(error) in seen or (error.__cause__ is not None and error.__context__ not in (None, error.__cause__)):
            return False
        if isinstance(error, aws.ClientError):
            if error.response.get("Error", {}).get("Code") not in {
                "RequestTimeout", "SlowDown", "ServiceUnavailable", "InternalError",
            }:
                return False
        elif not (isinstance(error, (aws.EndpointConnectionError, aws.ConnectTimeoutError, aws.ReadTimeoutError,
                                     aws.ConnectionClosedError, ConnectionError, TimeoutError))
                  or seen and isinstance(error, (ConnectTimeoutError, ProtocolError, ReadTimeoutError))):
            return False
        seen.add(id(error))
        error = error.__cause__ or error.__context__
    return bool(seen)


def run_registration_task(worker, context, candidate):
    """Allow the scheduler to retry known network failures, never bad credentials or input."""

    try:
        worker.register_candidate(context, candidate)
    except MissingRecommendationProbe:
        raise
    except Exception as error:
        if _registration_transport_error(error):
            raise
        if _registration_timeout(error):
            raise RuntimeError(f"Registration timeout ({type(error).__name__})") from None
        _stop_without_retry("Registration", error)
