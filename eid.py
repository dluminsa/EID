import json
import re
import sys
import traceback
import warnings
import asyncio
from pathlib import Path

import pandas as pd
import streamlit as st

try:
    import requests
except ModuleNotFoundError as exc:
    raise SystemExit(
        "Missing dependency: requests. Install it with: pip install requests"
    ) from exc


# ==============================
# Configuration
# ==============================
BASE_URL = "https://irrds.cphl.go.ug"
LOGIN_PAGE_URL = f"{BASE_URL}/auth/login"
LOGIN_API_URL = f"{BASE_URL}/api/auth/login"
ME_API_URL = f"{BASE_URL}/api/auth/me"
TRPC_URL = f"{BASE_URL}/api/trpc"

FINAL_OUTPUT_DIR = Path(r"C:\Users\Desire Luminsa\Desktop\PROJECT CENTCOM\EXTRACTS\PENDING\EID")
CREDENTIALS_FILE = Path(r"C:\Users\Desire Luminsa\Desktop\PROJECT CENTCOM\PROGRAMS\EID\CREDENTIALS.csv")

PAGE_SIZE = 100
MAX_EMPTY_PAGES = 1

COMMON_HEADERS = {
    "accept": "application/json, text/plain, */*",
    "content-type": "application/json",
    "user-agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/148.0.0.0 Safari/537.36"
    ),
}

TRPC_HEADERS = {
    **COMMON_HEADERS,
    "x-trpc-source": "nextjs-react",
}


# ==============================
# Windows compatibility
# ==============================
if sys.platform.startswith("win"):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        if hasattr(asyncio, "WindowsProactorEventLoopPolicy"):
            asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())


def make_session() -> requests.Session:
    session = requests.Session()
    session.headers.update(COMMON_HEADERS)
    return session


def extract_token(value):
    if isinstance(value, dict):
        for key in ("accessToken", "access_token", "token", "jwt"):
            token = value.get(key)
            if isinstance(token, str) and token:
                return token
        for item in value.values():
            token = extract_token(item)
            if token:
                return token
    elif isinstance(value, list):
        for item in value:
            token = extract_token(item)
            if token:
                return token
    return None


def login(session: requests.Session, username: str, password: str) -> dict:
    session.get(LOGIN_PAGE_URL, timeout=60)
    response = session.post(
        LOGIN_API_URL,
        json={"username": username, "password": password},
        headers={**COMMON_HEADERS, "referer": LOGIN_PAGE_URL},
        timeout=60,
    )
    response.raise_for_status()

    data = response.json()
    token = extract_token(data)
    if token:
        session.headers.update({"authorization": f"Bearer {token}"})

    me = session.get(ME_API_URL, headers={**COMMON_HEADERS, "referer": LOGIN_PAGE_URL}, timeout=60)
    me.raise_for_status()
    return me.json()


def undefined_meta(*keys: str) -> dict:
    return {"values": {key: ["undefined"] for key in keys}, "v": 1}


def trpc_input(payload: dict) -> str:
    return json.dumps(payload, separators=(",", ":"))


def trpc_get(
    session: requests.Session,
    procedure: str,
    payload: dict,
    referer: str,
) -> object:
    response = session.get(
        f"{TRPC_URL}/{procedure}",
        params={"batch": "1", "input": trpc_input(payload)},
        headers={**TRPC_HEADERS, "referer": referer},
        timeout=120,
    )
    response.raise_for_status()
    return unwrap_trpc_response(response.json())


def unwrap_trpc_response(value):
    if isinstance(value, list) and len(value) == 1:
        return unwrap_trpc_response(value[0])
    if isinstance(value, dict):
        if "result" in value:
            return unwrap_trpc_response(value["result"])
        if "data" in value and set(value.keys()).issubset({"data"}):
            return unwrap_trpc_response(value["data"])
        if "json" in value and set(value.keys()).issubset({"json", "meta"}):
            return unwrap_trpc_response(value["json"])
    return value


def walk_dicts(value):
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from walk_dicts(item)
    elif isinstance(value, list):
        for item in value:
            yield from walk_dicts(item)


def best_list_of_dicts(value, preferred_keys=()):
    if isinstance(value, dict):
        for key in preferred_keys:
            rows = value.get(key)
            if isinstance(rows, list) and all(isinstance(row, dict) for row in rows):
                return rows
        for item in value.values():
            rows = best_list_of_dicts(item, preferred_keys)
            if rows is not None:
                return rows
    elif isinstance(value, list):
        if all(isinstance(row, dict) for row in value):
            return value
        for item in value:
            rows = best_list_of_dicts(item, preferred_keys)
            if rows is not None:
                return rows
    return None


def text_value(record: dict, keys: tuple[str, ...]) -> str:
    for key in keys:
        value = record.get(key)
        if value is not None:
            return str(value).strip()
    return ""


def numeric_value(record: dict, keys: tuple[str, ...]):
    for key in keys:
        value = record.get(key)
        if value in (None, ""):
            continue
        try:
            return int(value)
        except (TypeError, ValueError):
            continue
    return None


def find_numeric_value(value, keys: tuple[str, ...]):
    for record in walk_dicts(value):
        found = numeric_value(record, keys)
        if found is not None:
            return found
    return None


def normalize_name(value: str) -> str:
    return re.sub(r"\s+", " ", str(value).strip()).casefold()


def get_facility_candidates(session: requests.Session, search_term) -> list[tuple[int, str]]:
    payload = {
        "0": {
            "json": {"limit": 20, "offset": 0, "searchTerm": search_term},
            "meta": undefined_meta("searchTerm"),
        }
    }
    data = trpc_get(
        session,
        "eid.getFacilitiesWithTestRequests",
        payload,
        referer=f"{BASE_URL}/eid/test-requests",
    )

    candidates = []
    seen_ids = set()
    for record in walk_dicts(data):
        facility_id = numeric_value(record, ("id", "facilityId"))
        name = text_value(record, ("name", "facilityName", "facility", "title"))
        if facility_id is not None and name and facility_id not in seen_ids:
            candidates.append((facility_id, name))
            seen_ids.add(facility_id)
    return candidates


def resolve_facility_id(session: requests.Session, me_data: dict, facility: str, search_terms=()) -> int:
    account_facility_id = find_numeric_value(
        me_data,
        ("facilityId", "facility_id", "facilityID", "currentFacilityId"),
    )
    if account_facility_id is not None:
        return account_facility_id

    terms = []
    for term in (facility, *search_terms):
        term = str(term).strip()
        if term and term.lower() != "nan" and term not in terms:
            terms.append(term)

    all_candidates = []
    for term in terms:
        candidates = get_facility_candidates(session, term)
        all_candidates.extend(candidates)
        target = normalize_name(term)
        for facility_id, name in candidates:
            if normalize_name(name) == target:
                return facility_id
        for facility_id, name in candidates:
            if target in normalize_name(name) or normalize_name(name) in target:
                return facility_id
        if len(candidates) == 1:
            return candidates[0][0]

    accessible_candidates = get_facility_candidates(session, None)
    if accessible_candidates:
        return accessible_candidates[0][0]

    unique_candidates = []
    seen_ids = set()
    for facility_id, name in all_candidates:
        if facility_id not in seen_ids:
            unique_candidates.append((facility_id, name))
            seen_ids.add(facility_id)

    available = ", ".join(f"{name}={facility_id}" for facility_id, name in unique_candidates[:10])
    raise RuntimeError(f"Could not resolve IRRDS facility ID for {facility}. Matches: {available}")


def get_test_request_page(session: requests.Session, facility_id: int, offset: int) -> list[dict]:
    payload = {
        "0": {
            "json": {
                "limit": PAGE_SIZE,
                "offset": offset,
                "searchTerm": None,
                "statusFilter": None,
                "testMethodFilter": None,
                "facilityId": facility_id,
            },
            "meta": undefined_meta(
                "searchTerm",
                "statusFilter",
                "testMethodFilter",
            ),
        }
    }
    data = trpc_get(
        session,
        "eid.getTestRequests",
        payload,
        referer=f"{BASE_URL}/eid/test-requests/{facility_id}",
    )
    rows = best_list_of_dicts(
        data,
        preferred_keys=("items", "records", "rows", "requests", "testRequests", "data"),
    )
    return rows or []


def get_pending_request_page(session: requests.Session, facility_id: int, offset: int) -> list[dict]:
    payload = {
        "0": {
            "json": {
                "limit": PAGE_SIZE,
                "offset": offset,
                "status": None,
                "search": None,
                "facilityId": facility_id,
            },
            "meta": undefined_meta("status", "search"),
        }
    }
    data = trpc_get(
        session,
        "eid.getRequests",
        payload,
        referer=f"{BASE_URL}/eid/pending-collection?facilityId={facility_id}",
    )
    rows = best_list_of_dicts(
        data,
        preferred_keys=("samples", "items", "records", "rows", "requests", "data"),
    )
    return rows or []


def get_pcr_types(session: requests.Session, facility_id: int) -> pd.DataFrame:
    all_rows = []
    empty_pages = 0

    for offset in range(0, 100000, PAGE_SIZE):
        rows = get_pending_request_page(session, facility_id, offset)
        if not rows:
            empty_pages += 1
            if empty_pages >= MAX_EMPTY_PAGES:
                break
            continue

        empty_pages = 0
        all_rows.extend(rows)
        if len(rows) < PAGE_SIZE:
            break

    if not all_rows:
        return pd.DataFrame(columns=["id", "pcr"])
    return pd.DataFrame(all_rows)[["id", "pcr"]]


def flatten_records(records: list[dict]) -> pd.DataFrame:
    if not records:
        return pd.DataFrame()
    return pd.json_normalize(records)


def download_facility(
    facility: str,
    username: str,
    password: str,
    search_terms=(),
) -> tuple[Path | None, int]:
    session = make_session()
    me_data = login(session, username, password)

    facility_id = resolve_facility_id(session, me_data, facility, search_terms=search_terms)
    all_rows = []
    empty_pages = 0

    for offset in range(0, 100000, PAGE_SIZE):
        rows = get_test_request_page(session, facility_id, offset)
        if not rows:
            empty_pages += 1
            if empty_pages >= MAX_EMPTY_PAGES:
                break
            continue

        empty_pages = 0
        all_rows.extend(rows)
        if len(rows) < PAGE_SIZE:
            break

    df = flatten_records(all_rows)
    if not df.empty:
        if "testsRequested" in df.columns:
            df = df[df["testsRequested"] != "SCD"]
        pcr_df = get_pcr_types(session, facility_id)
        if not pcr_df.empty:
            df = df.merge(pcr_df, on="id", how="left")
        df.insert(0, "IRRDS_FACILITY_ID", facility_id)
        df.insert(0, "FACILITY", facility)

    if df.empty:
        return None, 0

    FINAL_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    out_file = FINAL_OUTPUT_DIR / f"{facility}.csv"
    df.to_csv(out_file, index=False)
    return out_file, len(df)


def get_filtered_df(raw_df: pd.DataFrame) -> pd.DataFrame:
    if "facility" not in raw_df.columns and "FACILITY" in raw_df.columns:
        raw_df["facility"] = raw_df["FACILITY"]

    cluster = st.selectbox("Select Cluster", sorted(raw_df["CLUSTER"].dropna().unique()), index=None)
    if cluster is None:
        st.stop()

    df = raw_df[raw_df["CLUSTER"] == cluster].copy()
    choice = st.radio(
        "DOWNLOAD FOR:",
        ["ALL", "DISTR", "FACILITY"],
        horizontal=True,
        index=None,
    )
    if choice is None:
        st.stop()

    if choice == "DISTR":
        district = st.selectbox("Select District", sorted(df["DISTRICT"].dropna().unique()), index=None)
        if district is None:
            st.stop()
        df = df[df["DISTRICT"] == district]

    if choice == "FACILITY":
        fac = st.selectbox("Select Facility", sorted(df["facility"].dropna().unique()), index=None)
        if fac is None:
            st.stop()
        df = df[df["facility"] == fac]

    return df


def main():
    st.title("EID Line-List Downloader - Direct API")
    st.caption("Uses the hidden IRRDS JSON endpoints instead of browser export clicks.")

    df = pd.read_csv(CREDENTIALS_FILE)
    df = get_filtered_df(df)

    facilities = sorted(df["facility"].dropna().unique())
    progress = st.progress(0.0)
    status = st.empty()
    failures = {}
    successes = []
    no_data = []

    for i, facility in enumerate(facilities, start=1):
        try:
            status.write(f"Downloading through API: {facility}")
            row = df[df["facility"] == facility].iloc[0]
            extra_terms = [row.get("FACILITY", ""), row.get("dhis2_name", "")]
            out_file, count = download_facility(
                facility,
                row["user"],
                row["pwd"],
                search_terms=extra_terms,
            )
            if out_file is None:
                no_data.append(facility)
            else:
                successes.append({"FACILITY": facility, "ROWS": count, "FILE": str(out_file)})
        except Exception as exc:
            failures[facility] = str(exc)
            traceback.print_exc()
        finally:
            progress.progress(i / len(facilities))

    if successes:
        st.success(f"Downloaded {len(successes)} facility file(s)")
        st.dataframe(pd.DataFrame(successes))

    if no_data:
        st.info(f"No data found for {len(no_data)} facility(s): {', '.join(no_data)}")

    if failures:
        failed_df = pd.DataFrame(
            [{"FACILITY": facility, "ERROR": error} for facility, error in failures.items()]
        )
        st.error("Some facilities failed")
        st.dataframe(failed_df)
        FINAL_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        failed_df.to_csv(FINAL_OUTPUT_DIR / "FAILED.csv", index=False)


if __name__ == "__main__":
    main()
