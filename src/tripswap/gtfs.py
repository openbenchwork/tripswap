"""Static GTFS loading, semantic trip signatures, and deterministic table serialization.

Small tables live in memory; ``stop_times`` is loaded into a temporary SQLite
database so that multi-million-row feeds stay well below the 2 GB memory budget.
"""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import os
import shutil
import sqlite3
import tempfile
import zipfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .errors import GtfsError
from .timeutil import (
    build_service_dates,
    format_gtfs_time,
    get_zoneinfo,
    parse_gtfs_time,
    parse_iso_date,
)

TABLE_FILES: dict[str, str] = {
    "agency": "agency.txt",
    "routes": "routes.txt",
    "trips": "trips.txt",
    "stops": "stops.txt",
    "stop_times": "stop_times.txt",
    "calendar": "calendar.txt",
    "calendar_dates": "calendar_dates.txt",
    "frequencies": "frequencies.txt",
    "feed_info": "feed_info.txt",
}
FILE_TABLES = {v: k for k, v in TABLE_FILES.items()}
REQUIRED_TABLES = ("routes", "trips", "stops", "stop_times")

DEFAULT_COLUMNS: dict[str, list[str]] = {
    "agency": ["agency_id", "agency_name", "agency_url", "agency_timezone"],
    "routes": ["route_id", "agency_id", "route_short_name", "route_long_name", "route_type"],
    "trips": ["route_id", "service_id", "trip_id", "trip_headsign", "direction_id"],
    "stops": ["stop_id", "stop_name", "stop_lat", "stop_lon", "location_type", "parent_station"],
    "stop_times": ["trip_id", "arrival_time", "departure_time", "stop_id", "stop_sequence"],
    "calendar": [
        "service_id",
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
        "sunday",
        "start_date",
        "end_date",
    ],
    "calendar_dates": ["service_id", "date", "exception_type"],
    "frequencies": ["trip_id", "start_time", "end_time", "headway_secs", "exact_times"],
    "feed_info": [
        "feed_publisher_name",
        "feed_publisher_url",
        "feed_lang",
        "feed_start_date",
        "feed_end_date",
        "feed_version",
    ],
}

STOP_TIMES_BATCH = 50_000
DEFAULT_MAX_TABLE_STOP_TIMES = 1_000_000


def _clean_cell(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _clean_row(row: Mapping[str, Any]) -> dict[str, str]:
    cleaned: dict[str, str] = {}
    for key, value in row.items():
        if key is None:
            continue
        name = str(key).replace("\ufeff", "").strip()
        if not name:
            continue
        cleaned[name] = _clean_cell(value)
    return cleaned


def _esc(text: str) -> str:
    return (
        text.replace("%", "%25")
        .replace("|", "%7C")
        .replace("\n", "%0A")
        .replace("\r", "%0D")
    )


def _zip_member(zf: zipfile.ZipFile, filename: str) -> str | None:
    names = zf.namelist()
    if filename in names:
        return filename
    for name in names:
        if not name.endswith("/") and os.path.basename(name) == filename:
            return name
    return None


def _read_csv_member(zf: zipfile.ZipFile, filename: str) -> list[dict[str, str]]:
    member = _zip_member(zf, filename)
    if member is None:
        return []
    with zf.open(member) as raw:
        reader = csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8-sig", newline=""))
        rows: list[dict[str, str]] = []
        for row in reader:
            if row is None:
                continue
            cleaned = _clean_row(row)
            if any(cleaned.values()):
                rows.append(cleaned)
        return rows


def file_sha256(path: str | os.PathLike[str]) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True)
class Agency:
    agency_id: str
    name: str
    timezone: str


@dataclass(frozen=True)
class FeedInfo:
    publisher_name: str = ""
    publisher_url: str = ""
    lang: str = ""
    start_date: str = ""
    end_date: str = ""
    version: str = ""
    feed_id: str = ""


@dataclass(frozen=True)
class Route:
    route_id: str
    short_name: str = ""
    long_name: str = ""
    route_type: str = ""
    agency_id: str = ""


@dataclass(frozen=True)
class Stop:
    stop_id: str
    name: str = ""
    lat: str = ""
    lon: str = ""
    location_type: str = ""
    parent_station: str = ""


@dataclass(frozen=True)
class Trip:
    trip_id: str
    route_id: str
    service_id: str
    direction_id: str = ""
    headsign: str = ""
    block_id: str = ""
    shape_id: str = ""


@dataclass(frozen=True)
class StopTime:
    stop_sequence: int
    stop_id: str
    arrival: int
    departure: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "stop_sequence": self.stop_sequence,
            "stop_id": self.stop_id,
            "arrival": self.arrival,
            "departure": self.departure,
        }


@dataclass(frozen=True)
class Frequency:
    start_time: int
    end_time: int
    headway_secs: int
    exact_times: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "start_time": self.start_time,
            "end_time": self.end_time,
            "headway_secs": self.headway_secs,
            "exact_times": self.exact_times,
        }


@dataclass(frozen=True)
class TripSignature:
    """Complete semantic identity of a static trip."""

    trip_id: str
    route_id: str
    direction_id: str
    service_id: str
    active_dates: tuple[dt.date, ...]
    stop_times: tuple[StopTime, ...]
    frequencies: tuple[Frequency, ...]

    @property
    def layout_hash(self) -> str:
        return hash_layout(self.route_id, self.stop_times, self.frequencies)

    @property
    def calendar_hash(self) -> str:
        return hash_calendar(self.active_dates)

    @property
    def semantic_hash(self) -> str:
        return hash_semantic(self.layout_hash, self.calendar_hash)

    def active_on(self, service_date: dt.date) -> bool:
        return service_date in self.active_dates

    def journey_on(self, service_date: dt.date) -> tuple[Any, ...] | None:
        """Passenger-visible journey on a specific service date (None if not active)."""
        if service_date not in self.active_dates:
            return None
        return (self.route_id, self.stop_times, self.frequencies)

    def first_stop_arrival(self) -> int:
        for stop_time in self.stop_times:
            if stop_time.arrival != -1:
                return stop_time.arrival
            if stop_time.departure != -1:
                return stop_time.departure
        return -1

    def to_dict(self) -> dict[str, Any]:
        return {
            "trip_id": self.trip_id,
            "route_id": self.route_id,
            "direction_id": self.direction_id,
            "service_id": self.service_id,
            "active_dates": [d.isoformat() for d in self.active_dates],
            "stop_times": [st.to_dict() for st in self.stop_times],
            "frequencies": [f.to_dict() for f in self.frequencies],
            "layout_hash": self.layout_hash,
            "calendar_hash": self.calendar_hash,
            "semantic_hash": self.semantic_hash,
        }


@dataclass(frozen=True)
class LayoutSummary:
    """Lightweight per-trip summary used for whole-feed matching without keeping all stop_times in RAM."""

    trip_id: str
    route_id: str
    service_id: str
    direction_id: str
    layout_hash: str
    n_stops: int
    first_sequence: int
    first_stop_id: str
    first_arrival: int
    first_departure: int
    last_sequence: int
    last_stop_id: str
    last_arrival: int
    last_departure: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "trip_id": self.trip_id,
            "route_id": self.route_id,
            "service_id": self.service_id,
            "direction_id": self.direction_id,
            "layout_hash": self.layout_hash,
            "n_stops": self.n_stops,
            "first_sequence": self.first_sequence,
            "first_stop_id": self.first_stop_id,
            "first_arrival": self.first_arrival,
            "first_departure": self.first_departure,
            "last_sequence": self.last_sequence,
            "last_stop_id": self.last_stop_id,
            "last_arrival": self.last_arrival,
            "last_departure": self.last_departure,
        }


def hash_layout(
    route_id: str,
    stop_times: Iterable[StopTime],
    frequencies: Iterable[Frequency] = (),
) -> str:
    hasher = hashlib.sha256()
    hasher.update(b"tripswap-layout-v1\n")
    hasher.update(f"route={_esc(route_id)}\n".encode())
    for st in stop_times:
        hasher.update(f"st={st.stop_sequence}|{_esc(st.stop_id)}|{st.arrival}|{st.departure}\n".encode())
    for freq in sorted(frequencies, key=lambda f: (f.start_time, f.end_time, f.headway_secs, f.exact_times)):
        hasher.update(f"fr={freq.start_time}|{freq.end_time}|{freq.headway_secs}|{freq.exact_times}\n".encode())
    return hasher.hexdigest()


def hash_calendar(active_dates: Iterable[dt.date]) -> str:
    hasher = hashlib.sha256()
    hasher.update(b"tripswap-calendar-v1\n")
    hasher.update(",".join(d.isoformat() for d in sorted(active_dates)).encode())
    return hasher.hexdigest()


def hash_semantic(layout_hash: str, calendar_hash: str) -> str:
    return hashlib.sha256(f"tripswap-semantic-v1\n{layout_hash}\n{calendar_hash}\n".encode()).hexdigest()


def combine_semantic_fingerprint(layout_hash: str, calendar_hash: str) -> str:
    """Semantic fingerprint from precomputed hashes (equivalent to TripSignature.semantic_hash)."""
    return hash_semantic(layout_hash, calendar_hash)


@dataclass
class GtfsTables:
    """Raw GTFS CSV tables as dictionaries of strings (suitable for fixtures and minimization)."""

    agency: list[dict[str, str]] = field(default_factory=list)
    routes: list[dict[str, str]] = field(default_factory=list)
    trips: list[dict[str, str]] = field(default_factory=list)
    stops: list[dict[str, str]] = field(default_factory=list)
    stop_times: list[dict[str, str]] = field(default_factory=list)
    calendar: list[dict[str, str]] = field(default_factory=list)
    calendar_dates: list[dict[str, str]] = field(default_factory=list)
    frequencies: list[dict[str, str]] = field(default_factory=list)
    feed_info: list[dict[str, str]] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> GtfsTables:
        kwargs: dict[str, list[dict[str, str]]] = {}
        for table in TABLE_FILES:
            raw_rows = data.get(table, []) or []
            rows: list[dict[str, str]] = []
            for row in raw_rows:
                if isinstance(row, Mapping):
                    cleaned = _clean_row(row)
                    if any(cleaned.values()):
                        rows.append(cleaned)
            kwargs[table] = rows
        return cls(**kwargs)

    def to_dict(self) -> dict[str, list[dict[str, str]]]:
        return {table: [dict(row) for row in getattr(self, table)] for table in TABLE_FILES}

    def copy(self) -> GtfsTables:
        return GtfsTables.from_dict(self.to_dict())

    def row_counts(self) -> dict[str, int]:
        return {table: len(getattr(self, table)) for table in TABLE_FILES}

    def write_zip(self, path_or_buf: str | os.PathLike[str] | io.BufferedIOBase) -> None:
        write_gtfs_zip(self, path_or_buf)


def load_gtfs_tables_from_zip(
    path: str | os.PathLike[str],
    *,
    max_stop_time_rows: int = DEFAULT_MAX_TABLE_STOP_TIMES,
) -> tuple[GtfsTables, str]:
    """Load every GTFS table into memory (small/medium feeds) and return (tables, sha256)."""
    digest = file_sha256(path)
    kwargs: dict[str, list[dict[str, str]]] = {}
    with zipfile.ZipFile(path) as zf:
        for table, filename in TABLE_FILES.items():
            rows = _read_csv_member(zf, filename)
            if table == "stop_times" and len(rows) > max_stop_time_rows:
                raise GtfsError(
                    f"stop_times.txt has {len(rows)} rows, above the in-memory table limit of {max_stop_time_rows}; "
                    "use Schedule.from_zip / evaluation for full feeds, or extract the relevant trip subset first"
                )
            kwargs[table] = rows
    return GtfsTables(**kwargs), digest


def _table_columns(table: str, rows: list[dict[str, str]]) -> list[str]:
    columns: list[str] = []
    seen: set[str] = set()
    for row in rows:
        for key in row:
            if key not in seen:
                seen.add(key)
                columns.append(key)
    for key in DEFAULT_COLUMNS.get(table, []):
        if key not in seen:
            seen.add(key)
            columns.append(key)
    return columns


def gtfs_zip_bytes(tables: GtfsTables) -> bytes:
    buffer = io.BytesIO()
    write_gtfs_zip(tables, buffer)
    return buffer.getvalue()


def write_gtfs_zip(tables: GtfsTables, path_or_buf: str | os.PathLike[str] | io.BufferedIOBase) -> None:
    """Write GTFS tables as a byte-deterministic ZIP (fixed timestamps, stable column order)."""
    target: Any = path_or_buf
    close_target = False
    if isinstance(path_or_buf, (str, os.PathLike)):
        target = open(path_or_buf, "wb")
        close_target = True
    try:
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for table, filename in TABLE_FILES.items():
                rows: list[dict[str, str]] = getattr(tables, table)
                if not rows and table not in REQUIRED_TABLES:
                    continue
                columns = _table_columns(table, rows)
                text = io.StringIO(newline="")
                writer = csv.DictWriter(
                    text,
                    fieldnames=columns,
                    extrasaction="ignore",
                    lineterminator="\n",
                )
                writer.writeheader()
                for row in rows:
                    writer.writerow({key: row.get(key, "") for key in columns})
                info = zipfile.ZipInfo(filename=filename, date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o644 << 16
                zf.writestr(info, text.getvalue().encode("utf-8"))
    finally:
        if close_target:
            target.close()


def _default_workdir() -> str | None:
    return os.environ.get("TRIPSWAP_WORKDIR") or None


class Schedule:
    """A loaded static GTFS schedule with disk-backed stop_times and semantic signatures."""

    def __init__(
        self,
        *,
        label: str,
        digest: str,
        workdir: str | os.PathLike[str] | None = None,
        in_memory: bool = False,
    ) -> None:
        self.label = label
        self.digest = digest
        self.variant_digest = digest[:8] if digest else ""
        self.feed_info = FeedInfo()
        self.agencies: list[Agency] = []
        self.agency_ids: set[str] = set()
        self.timezone = "UTC"
        self.routes: dict[str, Route] = {}
        self.trips: dict[str, Trip] = {}
        self.stops: dict[str, Stop] = {}
        self.service_dates: dict[str, frozenset[dt.date]] = {}
        self.frequencies: dict[str, tuple[Frequency, ...]] = {}
        self.warnings: list[str] = []
        self._summaries: dict[str, LayoutSummary] | None = None
        self._sig_cache: dict[str, TripSignature] = {}
        self._in_memory = in_memory
        self._tmpdir: str | None = None
        if in_memory:
            self._con = sqlite3.connect(":memory:")
        else:
            parent = workdir if workdir is not None else _default_workdir()
            if parent:
                os.makedirs(parent, exist_ok=True)
            self._tmpdir = tempfile.mkdtemp(prefix="tripswap-db-", dir=parent)
            self._con = sqlite3.connect(os.path.join(self._tmpdir, "stop_times.sqlite"))
            self._con.executescript(
                "PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA temp_store=FILE; PRAGMA cache_size=-100000;"
            )
        self._con.execute(
            "CREATE TABLE stop_times (trip_id TEXT NOT NULL, seq INTEGER NOT NULL, arr INTEGER NOT NULL, "
            "dep INTEGER NOT NULL, stop_id TEXT NOT NULL)"
        )

    # ------------------------------------------------------------------ loaders
    @classmethod
    def from_zip(
        cls,
        path: str | os.PathLike[str],
        *,
        label: str | None = None,
        workdir: str | os.PathLike[str] | None = None,
    ) -> Schedule:
        path = Path(path)
        if not path.is_file():
            raise GtfsError(f"GTFS archive not found: {path}")
        digest = file_sha256(path)
        schedule = cls(label=label or path.name, digest=digest, workdir=workdir)
        try:
            with zipfile.ZipFile(path) as zf:
                schedule._load_zip(zf)
            schedule._finish_loading()
        except Exception:
            schedule.close()
            raise
        return schedule

    @classmethod
    def from_tables(
        cls,
        tables: GtfsTables | Mapping[str, Any],
        *,
        label: str = "tables",
        digest: str = "",
    ) -> Schedule:
        if not isinstance(tables, GtfsTables):
            tables = GtfsTables.from_dict(tables)
        schedule = cls(label=label, digest=digest, in_memory=True)
        try:
            schedule._load_tables(tables)
            schedule._finish_loading()
        except Exception:
            schedule.close()
            raise
        return schedule

    def _load_zip(self, zf: zipfile.ZipFile) -> None:
        for filename in ("routes.txt", "trips.txt", "stops.txt", "stop_times.txt"):
            if _zip_member(zf, filename) is None:
                raise GtfsError(f"missing required GTFS file: {filename}")
        if _zip_member(zf, "calendar.txt") is None and _zip_member(zf, "calendar_dates.txt") is None:
            raise GtfsError("GTFS archive must contain calendar.txt or calendar_dates.txt")

        self._load_small_tables(
            agency=_read_csv_member(zf, "agency.txt"),
            routes=_read_csv_member(zf, "routes.txt"),
            trips=_read_csv_member(zf, "trips.txt"),
            stops=_read_csv_member(zf, "stops.txt"),
            calendar=_read_csv_member(zf, "calendar.txt"),
            calendar_dates=_read_csv_member(zf, "calendar_dates.txt"),
            frequencies=_read_csv_member(zf, "frequencies.txt"),
            feed_info=_read_csv_member(zf, "feed_info.txt"),
        )

        member = _zip_member(zf, "stop_times.txt")
        assert member is not None
        skipped_unknown = 0
        skipped_blank = 0
        with zf.open(member) as raw:
            reader = csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8-sig", newline=""))
            header = set(reader.fieldnames or [])
            for required in ("trip_id", "stop_sequence", "stop_id", "arrival_time", "departure_time"):
                if required not in header:
                    raise GtfsError(f"stop_times.txt missing required column: {required}")
            batch: list[tuple[str, int, int, int, str]] = []
            conn = self._con
            for line_no, row in enumerate(reader, start=2):
                if row is None:
                    continue
                cleaned = _clean_row(row)
                if not any(cleaned.values()):
                    skipped_blank += 1
                    continue
                trip_id = cleaned.get("trip_id", "")
                if trip_id not in self.trips:
                    skipped_unknown += 1
                    continue
                seq_text = cleaned.get("stop_sequence", "")
                stop_id = cleaned.get("stop_id", "")
                if not seq_text or not stop_id:
                    raise GtfsError(f"stop_times.txt line {line_no}: missing stop_sequence or stop_id")
                try:
                    seq = int(seq_text)
                except ValueError as exc:
                    raise GtfsError(f"stop_times.txt line {line_no}: invalid stop_sequence {seq_text!r}") from exc
                if seq < 0:
                    raise GtfsError(f"stop_times.txt line {line_no}: negative stop_sequence {seq}")
                arr_text = cleaned.get("arrival_time", "")
                dep_text = cleaned.get("departure_time", "")
                try:
                    arr = parse_gtfs_time(arr_text) if arr_text else -1
                    dep = parse_gtfs_time(dep_text) if dep_text else -1
                except GtfsError as exc:
                    raise GtfsError(f"stop_times.txt line {line_no}: {exc}") from exc
                batch.append((trip_id, seq, arr, dep, stop_id))
                if len(batch) >= STOP_TIMES_BATCH:
                    conn.executemany("INSERT INTO stop_times VALUES (?,?,?,?,?)", batch)
                    conn.commit()
                    batch = []
            if batch:
                conn.executemany("INSERT INTO stop_times VALUES (?,?,?,?,?)", batch)
                conn.commit()
        if skipped_unknown:
            self.warnings.append(f"ignored {skipped_unknown} stop_times rows referencing unknown trip_ids")
        if skipped_blank:
            self.warnings.append(f"ignored {skipped_blank} blank stop_times rows")

    def _load_tables(self, tables: GtfsTables) -> None:
        for table in REQUIRED_TABLES:
            if not getattr(tables, table):
                raise GtfsError(f"missing required GTFS table: {table}")
        if not tables.calendar and not tables.calendar_dates:
            raise GtfsError("GTFS data must contain calendar or calendar_dates rows")
        self._load_small_tables(
            agency=tables.agency,
            routes=tables.routes,
            trips=tables.trips,
            stops=tables.stops,
            calendar=tables.calendar,
            calendar_dates=tables.calendar_dates,
            frequencies=tables.frequencies,
            feed_info=tables.feed_info,
        )
        batch: list[tuple[str, int, int, int, str]] = []
        skipped_unknown = 0
        for index, row in enumerate(tables.stop_times, start=1):
            trip_id = row.get("trip_id", "")
            if trip_id not in self.trips:
                skipped_unknown += 1
                continue
            seq_text = row.get("stop_sequence", "")
            stop_id = row.get("stop_id", "")
            if not seq_text or not stop_id:
                raise GtfsError(f"stop_times row {index}: missing stop_sequence or stop_id")
            try:
                seq = int(seq_text)
            except ValueError as exc:
                raise GtfsError(f"stop_times row {index}: invalid stop_sequence {seq_text!r}") from exc
            if seq < 0:
                raise GtfsError(f"stop_times row {index}: negative stop_sequence {seq}")
            arr_text = row.get("arrival_time", "")
            dep_text = row.get("departure_time", "")
            try:
                arr = parse_gtfs_time(arr_text) if arr_text else -1
                dep = parse_gtfs_time(dep_text) if dep_text else -1
            except GtfsError as exc:
                raise GtfsError(f"stop_times row {index}: {exc}") from exc
            batch.append((trip_id, seq, arr, dep, stop_id))
        if skipped_unknown:
            self.warnings.append(f"ignored {skipped_unknown} stop_times rows referencing unknown trip_ids")
        if batch:
            self._con.executemany("INSERT INTO stop_times VALUES (?,?,?,?,?)", batch)
            self._con.commit()

    def _load_small_tables(
        self,
        *,
        agency: list[dict[str, str]],
        routes: list[dict[str, str]],
        trips: list[dict[str, str]],
        stops: list[dict[str, str]],
        calendar: list[dict[str, str]],
        calendar_dates: list[dict[str, str]],
        frequencies: list[dict[str, str]],
        feed_info: list[dict[str, str]],
    ) -> None:
        self.agencies = [
            Agency(
                agency_id=row.get("agency_id", ""),
                name=row.get("agency_name", ""),
                timezone=row.get("agency_timezone", "") or "UTC",
            )
            for row in agency
        ]
        self.agency_ids = {a.agency_id for a in self.agencies if a.agency_id}
        timezone = next((a.timezone for a in self.agencies if a.timezone), "UTC")
        get_zoneinfo(timezone)  # validate early
        self.timezone = timezone

        if feed_info:
            row = feed_info[0]
            self.feed_info = FeedInfo(
                publisher_name=row.get("feed_publisher_name", ""),
                publisher_url=row.get("feed_publisher_url", ""),
                lang=row.get("feed_lang", ""),
                start_date=row.get("feed_start_date", ""),
                end_date=row.get("feed_end_date", ""),
                version=row.get("feed_version", ""),
                feed_id=row.get("feed_id", ""),
            )

        for index, row in enumerate(routes, start=1):
            route_id = row.get("route_id", "")
            if not route_id:
                raise GtfsError(f"routes row {index}: missing route_id")
            if route_id in self.routes:
                self.warnings.append(f"duplicate route_id {route_id!r}; keeping first")
                continue
            self.routes[route_id] = Route(
                route_id=route_id,
                short_name=row.get("route_short_name", ""),
                long_name=row.get("route_long_name", ""),
                route_type=row.get("route_type", ""),
                agency_id=row.get("agency_id", ""),
            )

        for index, row in enumerate(stops, start=1):
            stop_id = row.get("stop_id", "")
            if not stop_id:
                raise GtfsError(f"stops row {index}: missing stop_id")
            if stop_id in self.stops:
                self.warnings.append(f"duplicate stop_id {stop_id!r}; keeping first")
                continue
            self.stops[stop_id] = Stop(
                stop_id=stop_id,
                name=row.get("stop_name", ""),
                lat=row.get("stop_lat", ""),
                lon=row.get("stop_lon", ""),
                location_type=row.get("location_type", ""),
                parent_station=row.get("parent_station", ""),
            )

        for index, row in enumerate(trips, start=1):
            trip_id = row.get("trip_id", "")
            route_id = row.get("route_id", "")
            service_id = row.get("service_id", "")
            if not trip_id or not route_id or not service_id:
                raise GtfsError(f"trips row {index}: missing trip_id, route_id, or service_id")
            if trip_id in self.trips:
                self.warnings.append(f"duplicate trip_id {trip_id!r}; keeping first")
                continue
            self.trips[trip_id] = Trip(
                trip_id=trip_id,
                route_id=route_id,
                service_id=service_id,
                direction_id=row.get("direction_id", ""),
                headsign=row.get("trip_headsign", ""),
                block_id=row.get("block_id", ""),
                shape_id=row.get("shape_id", ""),
            )

        self.service_dates = build_service_dates(calendar, calendar_dates)

        freq_map: dict[str, list[Frequency]] = {}
        for index, row in enumerate(frequencies, start=1):
            trip_id = row.get("trip_id", "")
            if not trip_id:
                raise GtfsError(f"frequencies row {index}: missing trip_id")
            try:
                start = parse_gtfs_time(row.get("start_time", ""))
                end = parse_gtfs_time(row.get("end_time", ""))
                headway = int(row.get("headway_secs", ""))
            except (GtfsError, ValueError) as exc:
                raise GtfsError(f"frequencies row {index}: invalid time/headway ({exc})") from exc
            if headway <= 0:
                raise GtfsError(f"frequencies row {index}: headway_secs must be positive")
            if end < start:
                raise GtfsError(f"frequencies row {index}: end_time before start_time")
            exact_raw = row.get("exact_times", "") or "0"
            if exact_raw not in {"0", "1"}:
                raise GtfsError(f"frequencies row {index}: invalid exact_times {exact_raw!r}")
            freq_map.setdefault(trip_id, []).append(
                Frequency(start_time=start, end_time=end, headway_secs=headway, exact_times=int(exact_raw))
            )
        self.frequencies = {
            trip_id: tuple(sorted(rows, key=lambda f: (f.start_time, f.end_time, f.headway_secs, f.exact_times)))
            for trip_id, rows in freq_map.items()
        }

    def _finish_loading(self) -> None:
        self._con.execute("CREATE INDEX idx_stop_times_trip ON stop_times(trip_id, seq)")
        self._con.commit()

        referenced_routes = {trip.route_id for trip in self.trips.values() if trip.route_id not in self.routes}
        referenced_services = {
            trip.service_id for trip in self.trips.values() if trip.service_id not in self.service_dates
        }
        if referenced_routes:
            self.warnings.append(f"{len(referenced_routes)} trip route_ids not present in routes.txt")
        if referenced_services:
            self.warnings.append(
                f"{len(referenced_services)} trip service_ids not present in calendar/calendar_dates"
            )

    # ------------------------------------------------------------------ lifecycle
    def close(self) -> None:
        try:
            self._con.close()
        except Exception:
            pass
        if self._tmpdir and os.path.isdir(self._tmpdir):
            shutil.rmtree(self._tmpdir, ignore_errors=True)
        self._tmpdir = None

    def __enter__(self) -> Schedule:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def __del__(self) -> None:  # best-effort cleanup for CLI/tests
        try:
            self.close()
        except Exception:
            pass

    # ------------------------------------------------------------------ queries
    def feed_version(self) -> str:
        return self.feed_info.version

    def trip_active_dates(self, trip_id: str) -> frozenset[dt.date]:
        trip = self.trips.get(trip_id)
        if trip is None:
            return frozenset()
        return self.service_dates.get(trip.service_id, frozenset())

    def active_on(self, trip_id: str, service_date: dt.date) -> bool:
        return service_date in self.trip_active_dates(trip_id)

    def stop_times(self, trip_id: str) -> tuple[StopTime, ...]:
        rows: list[StopTime] = []
        seen: set[int] = set()
        for seq, stop_id, arr, dep in self._con.execute(
            "SELECT seq, stop_id, arr, dep FROM stop_times WHERE trip_id = ? ORDER BY seq, rowid",
            (trip_id,),
        ):
            if seq in seen:
                continue
            seen.add(seq)
            rows.append(StopTime(stop_sequence=int(seq), stop_id=str(stop_id), arrival=int(arr), departure=int(dep)))
        return tuple(rows)

    def signature(self, trip_id: str) -> TripSignature:
        cached = self._sig_cache.get(trip_id)
        if cached is not None:
            return cached
        trip = self.trips[trip_id]
        signature = TripSignature(
            trip_id=trip.trip_id,
            route_id=trip.route_id,
            direction_id=trip.direction_id,
            service_id=trip.service_id,
            active_dates=tuple(sorted(self.service_dates.get(trip.service_id, frozenset()))),
            stop_times=self.stop_times(trip_id),
            frequencies=self.frequencies.get(trip_id, ()),
        )
        self._sig_cache[trip_id] = signature
        return signature

    def signatures(self, trip_ids: Iterable[str]) -> dict[str, TripSignature]:
        return {trip_id: self.signature(trip_id) for trip_id in trip_ids if trip_id in self.trips}

    def summaries(self) -> dict[str, LayoutSummary]:
        """Compute and cache lightweight layout summaries for every trip in one streaming pass."""
        if self._summaries is not None:
            return self._summaries
        summaries: dict[str, LayoutSummary] = {}
        freq_canon: dict[str, list[Frequency]] = self.frequencies
        trips = self.trips

        def new_hasher(route_id: str) -> "hashlib._Hash":
            hasher = hashlib.sha256()
            hasher.update(b"tripswap-layout-v1\n")
            hasher.update(f"route={_esc(route_id)}\n".encode())
            return hasher

        def finish(hasher: "hashlib._Hash", trip_id: str) -> str:
            for freq in freq_canon.get(trip_id, ()):
                hasher.update(
                    f"fr={freq.start_time}|{freq.end_time}|{freq.headway_secs}|{freq.exact_times}\n".encode()
                )
            return hasher.hexdigest()

        current_trip: str | None = None
        hasher: "hashlib._Hash | None" = None
        last_seq: int | None = None
        n_stops = 0
        first_seq = 0
        first_stop = ""
        first_arr = -1
        first_dep = -1
        last_seq_seen = 0
        last_stop = ""
        last_arr = -1
        last_dep = -1

        def flush() -> None:
            nonlocal current_trip, hasher
            if current_trip is None or hasher is None:
                return
            trip = trips[current_trip]
            summaries[current_trip] = LayoutSummary(
                trip_id=current_trip,
                route_id=trip.route_id,
                service_id=trip.service_id,
                direction_id=trip.direction_id,
                layout_hash=finish(hasher, current_trip),
                n_stops=n_stops,
                first_sequence=first_seq,
                first_stop_id=first_stop,
                first_arrival=first_arr,
                first_departure=first_dep,
                last_sequence=last_seq_seen,
                last_stop_id=last_stop,
                last_arrival=last_arr,
                last_departure=last_dep,
            )

        cursor = self._con.execute(
            "SELECT trip_id, seq, arr, dep, stop_id FROM stop_times ORDER BY trip_id, seq, rowid"
        )
        for trip_id, seq, arr, dep, stop_id in cursor:
            if trip_id != current_trip:
                flush()
                current_trip = str(trip_id)
                hasher = new_hasher(trips[current_trip].route_id)
                last_seq = None
                n_stops = 0
                first_seq = 0
                first_stop = ""
                first_arr = -1
                first_dep = -1
                last_seq_seen = 0
                last_stop = ""
                last_arr = -1
                last_dep = -1
            seq_int = int(seq)
            if last_seq is not None and seq_int == last_seq:
                continue
            arr_int = int(arr)
            dep_int = int(dep)
            stop_text = str(stop_id)
            if hasher is not None:
                hasher.update(f"st={seq_int}|{_esc(stop_text)}|{arr_int}|{dep_int}\n".encode())
            if n_stops == 0:
                first_seq = seq_int
                first_stop = stop_text
                first_arr = arr_int
                first_dep = dep_int
            n_stops += 1
            last_seq = seq_int
            last_seq_seen = seq_int
            last_stop = stop_text
            last_arr = arr_int
            last_dep = dep_int
        flush()

        for trip_id, trip in trips.items():
            if trip_id in summaries:
                continue
            hasher = new_hasher(trip.route_id)
            summaries[trip_id] = LayoutSummary(
                trip_id=trip_id,
                route_id=trip.route_id,
                service_id=trip.service_id,
                direction_id=trip.direction_id,
                layout_hash=finish(hasher, trip_id),
                n_stops=0,
                first_sequence=0,
                first_stop_id="",
                first_arrival=-1,
                first_departure=-1,
                last_sequence=0,
                last_stop_id="",
                last_arrival=-1,
                last_departure=-1,
            )
        self._summaries = summaries
        return summaries

    def calendar_fingerprint(self, service_id: str) -> str:
        return hash_calendar(self.service_dates.get(service_id, frozenset()))

    def semantic_fingerprint(self, summary: LayoutSummary) -> str:
        return hash_semantic(summary.layout_hash, self.calendar_fingerprint(summary.service_id))

    def summary_semantic_fingerprint(self, trip_id: str) -> str:
        return self.semantic_fingerprint(self.summaries()[trip_id])

    def describe_trip(self, trip_id: str) -> dict[str, Any]:
        sig = self.signature(trip_id)
        return {
            **sig.to_dict(),
            "direction_id": sig.direction_id,
            "active_dates": [d.isoformat() for d in sig.active_dates],
            "first_stop_name": self.stops.get(sig.stop_times[0].stop_id).name
            if sig.stop_times and sig.stop_times[0].stop_id in self.stops
            else "",
        }

    def stop_label(self, stop_id: str) -> str:
        stop = self.stops.get(stop_id)
        if stop is None:
            return stop_id
        return f"{stop_id} ({stop.name})" if stop.name else stop_id

    def stop_name(self, stop_id: str) -> str:
        stop = self.stops.get(stop_id)
        return stop.name if stop is not None else ""

    def time_string(self, seconds: int) -> str:
        if seconds < 0:
            return ""
        return format_gtfs_time(seconds)


def parse_iso_or_gtfs_date(value: str) -> dt.date:
    text = value.strip()
    if "-" in text:
        return parse_iso_date(text)
    from .timeutil import parse_gtfs_date

    return parse_gtfs_date(text)
