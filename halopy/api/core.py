import logging

from halopy.api.overrides import RECORD_KEYS
from halopy.api.paths import Endpoint
from halopy.client import HaloClient

logger = logging.getLogger(__name__)


def get_field_by_attribute(attr_value, fields, case_sensitive=False, attr_name="name"):
    """
    takes name of field and field array and returns a dict if found else empty dict
    """
    if case_sensitive:
        lookup = {f.get(attr_name): f for f in fields if f.get(attr_name) is not None}
    else:
        lookup = {f.get(attr_name, "").lower(): f for f in fields if f.get(attr_name) is not None}
        attr_value = attr_value.lower()
    return lookup.get(attr_value, {})


def pageination_supported(endpoint: Endpoint, method: str):
    for param in ['page_no', 'page_size', 'pageinate']:
        if param not in getattr(endpoint, method.upper()).query_params:
            return False
    return True

def _get_records(json_response, records_key=""):
    """
    Pull the records out of a wrapped list response.

    With records_key, only that field will do. Without it, the response must hold
    a single list; guessing between several could return the wrong data.
    :return: (records, record_count)
    """
    record_count = json_response.get("record_count")
    if records_key:
        if records_key not in json_response and record_count != 0:
            raise ValueError(f"Expected records under {records_key!r}, got fields {list(json_response)}")
        return json_response.get(records_key) or [], record_count

    list_keys = [key for key, value in json_response.items() if isinstance(value, list)]
    if len(list_keys) > 1:
        raise ValueError(f"Can't tell which list holds the records: {list_keys}. Pass records_key= to "
                         f"list_record(), or add the object to RECORD_KEYS in halopy/api/overrides.py")
    return (json_response[list_keys[0]] if list_keys else []), record_count

def list_record(client: HaloClient, object_name: type[any], pageinate: bool = True, page_size: int = 50,
                page_no: int | None = None, records_key: str | None = None, **kwargs):
    """
    List an object's records, always as a list[dict].

    Omitting page_no fetches every page. records_key names the response field that
    holds the records, for objects RECORD_KEYS doesn't cover.
    """
    if records_key is None:
        records_key = RECORD_KEYS.get(getattr(object_name, "__name__", ""), "")

    if pageination_supported(object_name, 'LIST') and pageinate:

        if page_no is not None:
            response = client.list(object_name, pageinate=pageinate, page_size=page_size, page_no=page_no, **kwargs).json()
            records, total = _get_records(response, records_key)
            return records
        else:
            records = []
            page = 1

            while True:
                response = client.list(object_name, pageinate=pageinate, page_size=page_size, page_no=page,
                                       **kwargs).json()
                batch, total = _get_records(response, records_key)
                if not batch:
                    break
                records.extend(batch)
                if total is not None and len(records) >= total:
                    break
                page += 1
            return records
    else:
        payload = client.list(object_name, **kwargs).json()
        # Halo is inconsistent here: usually a bare array, sometimes a wrapped list
        # ({"record_count": n, "actions": [...]}), occasionally one unwrapped record.
        if payload is None:
            return []
        if isinstance(payload, list):
            return payload
        if records_key in payload or "record_count" in payload:
            records, total = _get_records(payload, records_key)
            # count= is the caller asking for fewer records, so a shortfall is expected
            if total is not None and len(records) < total and "count" not in kwargs:
                logger.warning("%s: Halo returned %d of %d records",
                               getattr(object_name, "__name__", object_name), len(records), total)
            return records
        return [payload]

