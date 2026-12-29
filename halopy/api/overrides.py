"""Hand-written corrections to the generated paths.py.

Halo's API spec has gaps. Record fixes here rather than in paths.py, where the
next regeneration would wipe them out. halopy/api/__init__.py applies them, so
they are in place however paths.py gets imported.
"""
from dataclasses import replace

import halopy.api.paths as paths

# Query params Halo accepts but the spec leaves out: (class name, endpoint) -> names.
EXTRA_QUERY_PARAMS: dict[tuple[str, str], list[str]] = {
    ("Field", "GET"): ["getlookupvalues"],
    ("Fieldinfo", "GET"): ["siteid", "clientid"],
}

# Which field of a wrapped LIST response ({"record_count": n, "<key>": [...]}) holds
# the records. Many of these responses carry other lists too (columns, statuses, ...).
RECORD_KEYS: dict[str, str] = {
    "Actions": "actions",
    "Asset": "assets",
    "Attachment": "attachments",
    "Automation": "automations",
    "Client": "clients",
    "Clientcontract": "contracts",
    "Configcommit": "commits",
    "Invoice": "invoices",
    "Kbarticle": "articles",
    "Opportunities": "tickets",
    "Projects": "tickets",
    "Purchaseorder": "purchaseorders",
    "Quotation": "quotes",
    "Recurringinvoice": "invoices",
    "Report": "reports",
    "Salesorder": "salesorders",
    "Service": "services",
    "Site": "sites",
    "Supplier": "suppliers",
    "Suppliercontract": "contracts",
    "Tickets": "tickets",
    "Users": "users",
}


def apply_overrides():
    """Merge EXTRA_QUERY_PARAMS into the endpoints in paths.py. Safe to run twice."""
    for (class_name, endpoint_name), names in EXTRA_QUERY_PARAMS.items():
        resource = getattr(paths, class_name)
        endpoint = getattr(resource, endpoint_name)
        missing = [n for n in names if n not in endpoint.query_params]
        setattr(resource, endpoint_name, replace(endpoint, query_params=[*endpoint.query_params, *missing]))
