"""Gestión de Google Drive y Google Sheets para El Refugio del Sauce."""

from __future__ import annotations

import io
import json
import os
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any

from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload

GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/spreadsheets",
]

FOLDER_MIME_TYPE = "application/vnd.google-apps.folder"
SPREADSHEET_MIME_TYPE = "application/vnd.google-apps.spreadsheet"
DEFAULT_SHEET_TITLE = "Control_Publicaciones_Sauce"
DEFAULT_PUBLISHED_FOLDER_NAME = "PUBLICADOS"
DEFAULT_CONTENT_PARENT_FOLDER_NAME = "CONTENIDO"
INACTIVE_PLATFORM_STATES: frozenset[str] = frozenset(
    {
        "",
        "-",
        "n/a",
        "na",
        "no",
        "no aplica",
        "omitido",
        "omitida",
        "desactivado",
        "desactivada",
        "inactivo",
        "inactiva",
        "skip",
        "skipped",
    }
)

MONTH_NAMES_ES: dict[int, str] = {
    1: "ENERO",
    2: "FEBRERO",
    3: "MARZO",
    4: "ABRIL",
    5: "MAYO",
    6: "JUNIO",
    7: "JULIO",
    8: "AGOSTO",
    9: "SEPTIEMBRE",
    10: "OCTUBRE",
    11: "NOVIEMBRE",
    12: "DICIEMBRE",
}

MONTH_ALIASES_ES: dict[int, list[str]] = {
    9: ["SEPTIEMBRE", "SETIEMBRE"],
}

MONTH_SHORT_ES: dict[int, str] = {
    1: "ENE",
    2: "FEB",
    3: "MAR",
    4: "ABR",
    5: "MAY",
    6: "JUN",
    7: "JUL",
    8: "AGO",
    9: "SEP",
    10: "OCT",
    11: "NOV",
    12: "DIC",
}

MONTH_SHORT_TO_NUM: dict[str, int] = {
    "ENE": 1,
    "FEB": 2,
    "MAR": 3,
    "ABR": 4,
    "MAY": 5,
    "JUN": 6,
    "JUL": 7,
    "AGO": 8,
    "SEP": 9,
    "SET": 9,
    "SEPT": 9,
    "OCT": 10,
    "NOV": 11,
    "DIC": 12,
}

MONTH_TOKEN_TO_NUM: dict[str, int] = {
    **MONTH_SHORT_TO_NUM,
    **{name: num for num, name in MONTH_NAMES_ES.items()},
    **{
        alias: num
        for num, aliases in MONTH_ALIASES_ES.items()
        for alias in aliases
    },
}

SHEET_HEADERS: list[str] = [
    "Fecha_Programada",
    "Titulo",
    "Archivo_MP4",
    "Copy_Descripcion",
    "Hashtags",
    "Tema_Pilar",
    "Tipo_Gancho",
    "Estado_IG",
    "Estado_FB",
    "Estado_TikTok",
    "URL_Publicacion",
    "Notas_Error",
]

_VIDEO_FILENAME_RE = re.compile(
    r"^\s*(.+)\s*-\s*(\d{1,2})\s+([A-Za-zÁÉÍÓÚÑáéíóúñ]{3,4})\.mp4\s*$",
    re.IGNORECASE,
)
_SUBFOLDER_NAME_RE = re.compile(
    r"^\s*-?\s*(.+)\s*-\s*(\d{1,2})\s*([A-Za-zÁÉÍÓÚÑáéíóúñ]{3,4})\s*$",
    re.IGNORECASE,
)
_MONTH_SUFFIX_RE = re.compile(
    r"(?:^|[\s\-_\d])([A-Za-zÁÉÍÓÚÑáéíóúñ]{3,4})\s*$",
    re.IGNORECASE,
)
_FLEXIBLE_DAY_MONTH_RE = re.compile(
    r"(?<!\d)(\d{1,2})(?:[\s\-_]+(?:de[\s\-_]+)?|(?=[A-Za-z]))([A-Za-z]{3,10})(?![A-Za-z])",
    re.IGNORECASE,
)
_ISO_DATE_RE = re.compile(r"(?<!\d)(20\d{2})[\-_](\d{1,2})[\-_](\d{1,2})(?!\d)")
_DMY_DATE_RE = re.compile(r"(?<!\d)(\d{1,2})[\-_](\d{1,2})[\-_](20\d{2})(?!\d)")


def _resolve_peru_tz() -> tzinfo:
    """Devuelve America/Lima con respaldo UTC-5 si no hay base tzdata instalada."""
    try:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        try:
            return ZoneInfo("America/Lima")
        except ZoneInfoNotFoundError:
            return timezone(timedelta(hours=-5), name="America/Lima")
    except ImportError:
        return timezone(timedelta(hours=-5), name="America/Lima")


PERU_TZ: tzinfo = _resolve_peru_tz()


@dataclass(frozen=True)
class DriveVideoFile:
    """Representa un archivo .mp4 localizado en Google Drive."""

    file_id: str
    name: str
    title: str
    day: int | None
    month_short: str
    size_bytes: int | None = None
    mime_type: str = "video/mp4"
    subfolder_name: str | None = None


@dataclass
class SheetRow:
    """Fila del Google Sheet de control mapeada por nombre de columna."""

    row_number: int
    values: dict[str, str]

    def get(self, key: str, default: str = "") -> str:
        return str(self.values.get(key, default) or "").strip()


@dataclass
class ControlSheetContext:
    """Referencia resuelta del Google Sheet de control."""

    spreadsheet_id: str
    tab_name: str
    headers: list[str]
    created_now: bool = False


def get_peru_now() -> datetime:
    """Devuelve fecha y hora actual en zona horaria America/Lima."""
    return datetime.now(PERU_TZ)


def get_peru_date(target_date_str: str | None = None) -> date:
    """Obtiene la fecha objetivo en Perú o valida una fecha manual YYYY-MM-DD."""
    cleaned = (target_date_str or "").strip()
    if not cleaned:
        return get_peru_now().date()
    parsed = normalize_date_str(cleaned)
    if parsed is None:
        raise ValueError(
            f"TARGET_DATE inválida '{cleaned}'. Usa formato YYYY-MM-DD (ej. 2026-12-08)."
        )
    return parsed


def get_month_folder_name(target_date: date) -> str:
    """Devuelve el nombre de la subcarpeta mensual en español y mayúsculas."""
    return MONTH_NAMES_ES[target_date.month]


def _strip_accents(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value)
    return "".join(ch for ch in normalized if not unicodedata.combining(ch))


def _clean_extracted_title(stem: str, start: int, end: int) -> str:
    """Elimina el fragmento de fecha [start:end] del nombre base y limpia separadores."""
    raw = f"{stem[:start]} {stem[end:]}"
    cleaned = re.sub(r"[\s\-_]+", " ", raw).strip(" -_\t")
    return cleaned or stem.strip()


def parse_video_filename(filename: str) -> tuple[str, int, str] | None:
    """Extrae (titulo, dia, mes_corto_normalizado) desde un nombre .mp4 con fecha."""
    cleaned = (filename or "").strip()
    if not cleaned.lower().endswith(".mp4"):
        return None

    match = _VIDEO_FILENAME_RE.match(cleaned)
    if match:
        raw_title, raw_day, raw_month = match.groups()
        title = raw_title.strip()
        if title:
            day = int(raw_day)
            if 1 <= day <= 31:
                month_token = _strip_accents(raw_month).upper().strip()
                month_num = MONTH_SHORT_TO_NUM.get(month_token)
                if month_num is not None:
                    return title, day, MONTH_SHORT_ES[month_num]
        return None

    stem = Path(cleaned).stem.strip()
    if not stem:
        return None
    stem_ascii = _strip_accents(stem)

    for m in _FLEXIBLE_DAY_MONTH_RE.finditer(stem_ascii):
        day = int(m.group(1))
        month_token = m.group(2).upper().strip()
        month_num = MONTH_TOKEN_TO_NUM.get(month_token)
        if 1 <= day <= 31 and month_num is not None:
            title = _clean_extracted_title(stem, m.start(), m.end())
            return title, day, MONTH_SHORT_ES[month_num]

    iso_match = _ISO_DATE_RE.search(stem_ascii)
    if iso_match:
        month = int(iso_match.group(2))
        day = int(iso_match.group(3))
        if 1 <= month <= 12 and 1 <= day <= 31:
            title = _clean_extracted_title(stem, iso_match.start(), iso_match.end())
            return title, day, MONTH_SHORT_ES[month]

    dmy_match = _DMY_DATE_RE.search(stem_ascii)
    if dmy_match:
        day = int(dmy_match.group(1))
        month = int(dmy_match.group(2))
        if 1 <= month <= 12 and 1 <= day <= 31:
            title = _clean_extracted_title(stem, dmy_match.start(), dmy_match.end())
            return title, day, MONTH_SHORT_ES[month]

    return None


def matches_target_date(filename: str, target_date: date) -> bool:
    """Indica si el nombre del archivo .mp4 coincide con el día y mes objetivo."""
    parsed = parse_video_filename(filename)
    if parsed is None:
        return False
    _, day, month_short = parsed
    return day == target_date.day and month_short == MONTH_SHORT_ES[target_date.month]


def parse_video_subfolder_name(folder_name: str) -> tuple[str, int, str] | None:
    """Extrae (titulo, dia, mes_corto_normalizado) de '- TEMA - NUMERO MES_3_LETRAS'."""
    match = _SUBFOLDER_NAME_RE.match(folder_name or "")
    if not match:
        return None
    raw_title, raw_day, raw_month = match.groups()
    title = raw_title.strip(" -\t")
    if not title:
        return None
    day = int(raw_day)
    if not 1 <= day <= 31:
        return None
    month_token = _strip_accents(raw_month).upper().strip()
    month_num = MONTH_SHORT_TO_NUM.get(month_token)
    if month_num is None:
        return None
    return title, day, MONTH_SHORT_ES[month_num]


def is_month_folder_name(folder_name: str, target_date: date) -> bool:
    """Devuelve True si la carpeta corresponde al nombre completo del mes objetivo (ej. DICIEMBRE)."""
    norm = _strip_accents(folder_name or "").strip().upper()
    if not norm:
        return False
    candidates = [MONTH_NAMES_ES[target_date.month]]
    candidates.extend(MONTH_ALIASES_ES.get(target_date.month, []))
    for month_name in candidates:
        if norm == month_name or re.search(rf"(?<![A-Z]){re.escape(month_name)}(?![A-Z])", norm):
            return True
    return False


def subfolder_matches_month(folder_name: str, target_date: date) -> bool:
    """Devuelve True si la subcarpeta corresponde al mes objetivo (completo o abreviatura de 3 letras)."""
    if is_month_folder_name(folder_name, target_date):
        return True

    expected_month = MONTH_SHORT_ES[target_date.month]
    parsed = parse_video_subfolder_name(folder_name)
    if parsed is not None:
        return parsed[2] == expected_month

    suffix_match = _MONTH_SUFFIX_RE.search((folder_name or "").strip())
    if not suffix_match:
        return False
    month_token = _strip_accents(suffix_match.group(1)).upper().strip()
    month_num = MONTH_SHORT_TO_NUM.get(month_token)
    if month_num is None:
        return False
    return MONTH_SHORT_ES[month_num] == expected_month


def normalize_date_str(value: str | None, reference_year: int | None = None) -> date | None:
    """Convierte distintos formatos comunes de fecha en Google Sheets a datetime.date."""
    cleaned = (value or "").strip()
    if not cleaned:
        return None
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue

    short_match = re.match(
        r"^\s*(\d{1,2})\s+([A-Za-zÁÉÍÓÚÑáéíóúñ]{3,4})\s*$",
        cleaned,
        re.IGNORECASE,
    )
    if short_match:
        day = int(short_match.group(1))
        month_token = _strip_accents(short_match.group(2)).upper()
        month_num = MONTH_SHORT_TO_NUM.get(month_token)
        if month_num is not None:
            year = reference_year or get_peru_now().year
            try:
                return date(year, month_num, day)
            except ValueError:
                return None
    return None


def is_pending(status_value: str | None) -> bool:
    """Solo devuelve True cuando el estado corresponde exactamente a 'Pendiente'."""
    return (status_value or "").strip().lower() == "pendiente"


def is_published(status_value: str | None) -> bool:
    """Devuelve True cuando el estado corresponde a 'Publicado'."""
    return _strip_accents(status_value or "").strip().lower() == "publicado"


def is_inactive_platform_state(status_value: str | None) -> bool:
    """Indica si el estado representa una red no activa o excluida en Control_Sauce."""
    return _strip_accents(status_value or "").strip().lower() in INACTIVE_PLATFORM_STATES


def is_row_fully_published(
    row: SheetRow,
    state_columns: tuple[str, ...] = ("Estado_IG", "Estado_FB", "Estado_TikTok"),
    available_headers: list[str] | None = None,
) -> bool:
    """Devuelve True si todas las redes activas de la fila están marcadas como 'Publicado'."""
    active_count = 0
    for col in state_columns:
        if available_headers is not None and col not in available_headers:
            continue
        val = row.get(col)
        if is_inactive_platform_state(val):
            continue
        active_count += 1
        if not is_published(val):
            return False
    return active_count > 0


def build_caption(copy_descripcion: str, hashtags: str, fallback_title: str = "") -> str:
    """Combina Copy_Descripcion y Hashtags en un texto limpio para publicación."""
    copy_clean = (copy_descripcion or "").strip()
    tags_clean = (hashtags or "").strip()
    parts = [part for part in (copy_clean, tags_clean) if part]
    if parts:
        return "\n\n".join(parts)
    return (fallback_title or "").strip()


def col_idx_to_letter(idx: int) -> str:
    """Convierte índice de columna base 0 (0 -> A, 25 -> Z, 26 -> AA) a letra A1."""
    if idx < 0:
        raise ValueError("El índice de columna debe ser >= 0.")
    result = ""
    current = idx + 1
    while current > 0:
        current, remainder = divmod(current - 1, 26)
        result = chr(65 + remainder) + result
    return result


def merge_publication_urls(existing_value: str, platform_label: str, new_url: str) -> str:
    """Agrega o reemplaza la URL publicada para una plataforma dentro de URL_Publicacion."""
    clean_url = (new_url or "").strip()
    if not clean_url:
        return (existing_value or "").strip()

    prefix = f"{platform_label}:"
    lines = [
        line.strip()
        for line in (existing_value or "").splitlines()
        if line.strip() and not line.strip().lower().startswith(prefix.lower())
    ]
    lines.append(f"{platform_label}: {clean_url}")
    return "\n".join(lines)


def update_error_notes(
    existing_value: str,
    platform_label: str,
    error_msg: str | None,
    timestamp_str: str | None = None,
) -> str:
    """Registra o limpia la nota de error por plataforma sin borrar errores de otras."""
    prefix = f"[{platform_label}]"
    lines = [
        line.strip()
        for line in (existing_value or "").splitlines()
        if line.strip() and not line.strip().lower().startswith(prefix.lower())
    ]
    if error_msg:
        ts = timestamp_str or get_peru_now().strftime("%Y-%m-%d %H:%M")
        sanitized = " ".join(str(error_msg).split())[:1500]
        lines.append(f"{prefix} ({ts}) {sanitized}")
    return "\n".join(lines)


def load_google_credentials(credentials_input: str) -> service_account.Credentials:
    """Carga credenciales de Service Account desde JSON en texto o ruta a archivo."""
    raw = (credentials_input or "").strip()
    if not raw:
        raise ValueError("Falta la variable GOOGLE_CREDENTIALS_JSON.")

    if raw.startswith("{"):
        try:
            info = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"GOOGLE_CREDENTIALS_JSON no contiene un JSON válido: {exc}") from exc
        return service_account.Credentials.from_service_account_info(
            info,
            scopes=GOOGLE_SCOPES,
        )

    cred_path = Path(raw)
    if not cred_path.is_file():
        raise ValueError(
            "GOOGLE_CREDENTIALS_JSON no es un JSON válido ni apunta a un archivo existente."
        )
    return service_account.Credentials.from_service_account_file(
        str(cred_path),
        scopes=GOOGLE_SCOPES,
    )


def _escape_drive_query_literal(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


def _extract_sheet_id(raw_value: str | None) -> str | None:
    """Extrae el ID de Google Sheet desde un ID directo o una URL de docs.google.com."""
    cleaned = (raw_value or "").strip()
    if not cleaned:
        return None
    url_match = re.search(r"/spreadsheets/d/([a-zA-Z0-9_-]+)", cleaned)
    if url_match:
        return url_match.group(1)
    return cleaned


def _extract_folder_id(raw_value: str | None) -> str | None:
    """Extrae el ID de una carpeta desde un ID directo o una URL de Google Drive."""
    cleaned = (raw_value or "").strip()
    if not cleaned:
        return None
    url_match = re.search(r"/folders/([a-zA-Z0-9_-]+)", cleaned)
    if url_match:
        return url_match.group(1)
    return cleaned


class DriveSheetsManager:
    """Cliente unificado para leer videos en Drive y gestionar el Sheet de control."""

    def __init__(
        self,
        lyra_root_folder_id: str,
        credentials_json: str,
        sauce_sheet_id: str | None = None,
        sauce_videos_folder_id: str | None = None,
        sauce_published_folder_id: str | None = None,
        drive_service: Any | None = None,
        sheets_service: Any | None = None,
    ) -> None:
        self.lyra_root_folder_id = _extract_folder_id(lyra_root_folder_id) or ""
        if not self.lyra_root_folder_id:
            raise ValueError("Falta la variable LYRA_ROOT_FOLDER_ID.")

        self.sauce_sheet_id = _extract_sheet_id(sauce_sheet_id)
        self.sauce_videos_folder_id = _extract_folder_id(sauce_videos_folder_id)
        self.sauce_published_folder_id = _extract_folder_id(sauce_published_folder_id)
        self._resolved_published_folder_id: str | None = None
        self._resolved_published_folder_name: str | None = None

        if drive_service is not None and sheets_service is not None:
            self.drive = drive_service
            self.sheets = sheets_service
        else:
            creds = load_google_credentials(credentials_json)
            self.drive = drive_service or build(
                "drive", "v3", credentials=creds, cache_discovery=False
            )
            self.sheets = sheets_service or build(
                "sheets", "v4", credentials=creds, cache_discovery=False
            )

    def _list_children(
        self,
        parent_id: str,
        extra_query: str = "",
        fields: str = "nextPageToken, files(id, name, mimeType, size, modifiedTime)",
        order_by: str | None = None,
    ) -> list[dict[str, Any]]:
        escaped_parent = _escape_drive_query_literal(parent_id)
        query_parts = [f"'{escaped_parent}' in parents", "trashed = false"]
        if extra_query:
            query_parts.append(extra_query)
        query = " and ".join(query_parts)

        items: list[dict[str, Any]] = []
        page_token: str | None = None
        while True:
            kwargs: dict[str, Any] = {
                "q": query,
                "fields": fields,
                "pageSize": 100,
                "supportsAllDrives": True,
                "includeItemsFromAllDrives": True,
            }
            if order_by:
                kwargs["orderBy"] = order_by
            if page_token:
                kwargs["pageToken"] = page_token
            response = self.drive.files().list(**kwargs).execute()
            items.extend(response.get("files", []))
            page_token = response.get("nextPageToken")
            if not page_token:
                break
        return items

    def find_subfolder(
        self, parent_id: str, folder_name: str, aliases: list[str] | None = None
    ) -> dict[str, Any] | None:
        """Busca una subcarpeta por nombre (sin distinguir mayúsculas/minúsculas)."""
        folders = self._list_children(
            parent_id,
            extra_query=f"mimeType = '{FOLDER_MIME_TYPE}'",
        )
        candidates = [_strip_accents(folder_name).strip().upper()]
        for alias in aliases or []:
            candidates.append(_strip_accents(alias).strip().upper())

        for target_upper in candidates:
            for folder in folders:
                name_upper = _strip_accents(folder.get("name", "")).strip().upper()
                if name_upper == target_upper:
                    return folder
        return None

    def get_sauce_folder_id(self) -> str:
        """Localiza la carpeta 'Sauce' dentro de LYRA_ROOT_FOLDER_ID."""
        folder = self.find_subfolder(self.lyra_root_folder_id, "Sauce")
        if not folder:
            raise FileNotFoundError(
                f"No se encontró la carpeta 'Sauce' dentro de Lyra ({self.lyra_root_folder_id})."
            )
        return str(folder["id"])

    def get_videos_folder_id(self, sauce_folder_id: str | None = None) -> str:
        """Devuelve la carpeta directa donde residen los .mp4 terminados (sin subcarpetas por mes)."""
        if self.sauce_videos_folder_id:
            return self.sauce_videos_folder_id
        return sauce_folder_id or self.get_sauce_folder_id()

    def get_folder_display_name(self, folder_id: str) -> str:
        """Obtiene el nombre visible de una carpeta en Drive (respaldo al ID si falla)."""
        try:
            meta = (
                self.drive.files()
                .get(fileId=folder_id, fields="name", supportsAllDrives=True)
                .execute()
            )
            name = str(meta.get("name") or "").strip()
            return name or folder_id
        except Exception:
            return folder_id

    def find_videos_for_date(
        self,
        target_date: date,
        sauce_folder_id: str | None = None,
    ) -> list[DriveVideoFile]:
        """Escanea carpetas mensuales (ej. DICIEMBRE), subcarpetas *DIC y .mp4 sueltos en videos_folder_id."""
        videos_folder_id = self.get_videos_folder_id(sauce_folder_id)
        expected_month = MONTH_SHORT_ES[target_date.month]

        def _is_folder(item: dict[str, Any]) -> bool:
            mime = str(item.get("mimeType") or "").strip()
            if mime:
                return mime == FOLDER_MIME_TYPE
            return not str(item.get("name", "")).strip().lower().endswith(".mp4")

        def _build_video(
            item: dict[str, Any],
            *,
            subfolder_name: str | None = None,
            sub_parsed: tuple[str, int, str] | None = None,
        ) -> DriveVideoFile:
            file_name = str(item.get("name", "")).strip()
            if sub_parsed is not None:
                title, day, month_short = sub_parsed
            else:
                file_parsed = parse_video_filename(file_name)
                if file_parsed is not None:
                    title, day, month_short = file_parsed
                else:
                    title = Path(file_name).stem.strip()
                    day = None
                    month_short = expected_month

            raw_size = item.get("size")
            size_bytes = int(raw_size) if raw_size is not None else None
            return DriveVideoFile(
                file_id=str(item["id"]),
                name=file_name,
                title=title,
                day=day,
                month_short=month_short,
                size_bytes=size_bytes,
                mime_type=str(item.get("mimeType") or "video/mp4"),
                subfolder_name=subfolder_name,
            )

        root_children = self._list_children(videos_folder_id, order_by="name")
        loose_files = [item for item in root_children if not _is_folder(item)]
        subfolders = [item for item in root_children if _is_folder(item)]

        matched: list[DriveVideoFile] = []
        seen_ids: set[str] = set()

        def _add_video(video: DriveVideoFile) -> None:
            if video.file_id not in seen_ids:
                seen_ids.add(video.file_id)
                matched.append(video)

        for item in loose_files:
            file_name = str(item.get("name", "")).strip()
            if not file_name.lower().endswith(".mp4"):
                continue
            _add_video(_build_video(item, subfolder_name=None))

        for folder in subfolders:
            folder_name = str(folder.get("name", "")).strip()
            if is_month_folder_name(folder_name, target_date):
                month_children = self._list_children(str(folder["id"]), order_by="name")
                for item in month_children:
                    if not _is_folder(item):
                        file_name = str(item.get("name", "")).strip()
                        if file_name.lower().endswith(".mp4"):
                            _add_video(_build_video(item, subfolder_name=folder_name))
                        continue

                    nested_name = str(item.get("name", "")).strip()
                    nested_parsed = parse_video_subfolder_name(nested_name)
                    if nested_parsed is not None and nested_parsed[2] != expected_month:
                        continue
                    nested_files = self._list_children(
                        str(item["id"]),
                        extra_query=f"mimeType != '{FOLDER_MIME_TYPE}'",
                        order_by="name",
                    )
                    for nested_item in nested_files:
                        file_name = str(nested_item.get("name", "")).strip()
                        if file_name.lower().endswith(".mp4"):
                            _add_video(
                                _build_video(
                                    nested_item,
                                    subfolder_name=nested_name,
                                    sub_parsed=nested_parsed,
                                )
                            )
            elif subfolder_matches_month(folder_name, target_date):
                sub_parsed = parse_video_subfolder_name(folder_name)
                files = self._list_children(
                    str(folder["id"]),
                    extra_query=f"mimeType != '{FOLDER_MIME_TYPE}'",
                    order_by="name",
                )
                for item in files:
                    file_name = str(item.get("name", "")).strip()
                    if not file_name.lower().endswith(".mp4"):
                        continue
                    _add_video(
                        _build_video(
                            item,
                            subfolder_name=folder_name,
                            sub_parsed=sub_parsed,
                        )
                    )

        return matched

    def download_video(self, file_id: str, destination_path: str | Path) -> Path:
        """Descarga un video desde Google Drive por streaming hacia un archivo local."""
        dest = Path(destination_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        request = self.drive.files().get_media(fileId=file_id, supportsAllDrives=True)
        with io.FileIO(str(dest), "wb") as fh:
            downloader = MediaIoBaseDownload(fh, request, chunksize=8 * 1024 * 1024)
            done = False
            while not done:
                _, done = downloader.next_chunk()
        if not dest.exists() or dest.stat().st_size == 0:
            raise RuntimeError(f"El archivo descargado desde Drive ({file_id}) está vacío.")
        return dest

    def get_published_folder_id(
        self,
        videos_folder_id: str | None = None,
        sauce_folder_id: str | None = None,
    ) -> str:
        """Resuelve el ID de la carpeta hermana PUBLICADOS dentro de la carpeta padre."""
        if self.sauce_published_folder_id:
            return self.sauce_published_folder_id
        if self._resolved_published_folder_id:
            return self._resolved_published_folder_id

        resolved_videos_id = videos_folder_id or self.get_videos_folder_id(sauce_folder_id)

        try:
            videos_meta = (
                self.drive.files()
                .get(fileId=resolved_videos_id, fields="id, name, parents", supportsAllDrives=True)
                .execute()
            )
            for parent_id in videos_meta.get("parents") or []:
                sibling = self.find_subfolder(str(parent_id), DEFAULT_PUBLISHED_FOLDER_NAME)
                if sibling and str(sibling["id"]) != resolved_videos_id:
                    self._resolved_published_folder_id = str(sibling["id"])
                    self._resolved_published_folder_name = str(
                        sibling.get("name") or DEFAULT_PUBLISHED_FOLDER_NAME
                    )
                    return self._resolved_published_folder_id
        except Exception:
            pass

        search_roots: list[str] = []
        if sauce_folder_id:
            search_roots.append(sauce_folder_id)
        else:
            try:
                search_roots.append(self.get_sauce_folder_id())
            except Exception:
                pass
        if self.lyra_root_folder_id not in search_roots:
            search_roots.append(self.lyra_root_folder_id)

        for root_id in search_roots:
            contenido = self.find_subfolder(root_id, DEFAULT_CONTENT_PARENT_FOLDER_NAME)
            if not contenido:
                continue
            published = self.find_subfolder(str(contenido["id"]), DEFAULT_PUBLISHED_FOLDER_NAME)
            if published and str(published["id"]) != resolved_videos_id:
                self._resolved_published_folder_id = str(published["id"])
                self._resolved_published_folder_name = str(
                    published.get("name") or DEFAULT_PUBLISHED_FOLDER_NAME
                )
                return self._resolved_published_folder_id

        raise FileNotFoundError(
            f"No se encontró la carpeta hermana '{DEFAULT_PUBLISHED_FOLDER_NAME}' "
            f"(dentro de '{DEFAULT_CONTENT_PARENT_FOLDER_NAME}'). "
            "Créala en Google Drive o configura SAUCE_PUBLISHED_FOLDER_ID."
        )

    def move_file_to_folder(self, file_id: str, destination_folder_id: str) -> bool:
        """Mueve un archivo en Google Drive a destination_folder_id (idempotente)."""
        file_meta = (
            self.drive.files()
            .get(fileId=file_id, fields="id, name, parents", supportsAllDrives=True)
            .execute()
        )
        current_parents = [str(p) for p in (file_meta.get("parents") or []) if p]
        if current_parents == [destination_folder_id]:
            return False

        update_kwargs: dict[str, Any] = {
            "fileId": file_id,
            "fields": "id, parents",
            "supportsAllDrives": True,
        }
        if destination_folder_id not in current_parents:
            update_kwargs["addParents"] = destination_folder_id
        parents_to_remove = [p for p in current_parents if p != destination_folder_id]
        if parents_to_remove:
            update_kwargs["removeParents"] = ",".join(parents_to_remove)

        self.drive.files().update(**update_kwargs).execute()
        return True

    def move_video_to_published_folder(
        self,
        file_id: str,
        videos_folder_id: str | None = None,
        sauce_folder_id: str | None = None,
    ) -> str | None:
        """Mueve un .mp4 hacia la carpeta PUBLICADOS y devuelve el nombre de destino si se movió."""
        dest_id = self.get_published_folder_id(
            videos_folder_id=videos_folder_id,
            sauce_folder_id=sauce_folder_id,
        )
        moved = self.move_file_to_folder(file_id, dest_id)
        if not moved:
            return None

        if not self._resolved_published_folder_name:
            if self.sauce_published_folder_id and dest_id == self.sauce_published_folder_id:
                self._resolved_published_folder_name = self.get_folder_display_name(dest_id)
            else:
                self._resolved_published_folder_name = DEFAULT_PUBLISHED_FOLDER_NAME
        return self._resolved_published_folder_name

    def _get_first_sheet_metadata(self, spreadsheet_id: str) -> tuple[int, str]:
        meta = (
            self.sheets.spreadsheets()
            .get(
                spreadsheetId=spreadsheet_id,
                fields="sheets(properties(sheetId,title))",
            )
            .execute()
        )
        sheets = meta.get("sheets", [])
        if not sheets:
            raise RuntimeError(f"El Google Sheet {spreadsheet_id} no tiene pestañas.")
        props = sheets[0]["properties"]
        return int(props.get("sheetId", 0)), str(props["title"])

    def _write_headers(self, spreadsheet_id: str, tab_name: str, sheet_id: int | None = None) -> None:
        end_col = col_idx_to_letter(len(SHEET_HEADERS) - 1)
        self.sheets.spreadsheets().values().update(
            spreadsheetId=spreadsheet_id,
            range=f"'{tab_name}'!A1:{end_col}1",
            valueInputOption="RAW",
            body={"values": [SHEET_HEADERS]},
        ).execute()

        if sheet_id is not None:
            try:
                self.sheets.spreadsheets().batchUpdate(
                    spreadsheetId=spreadsheet_id,
                    body={
                        "requests": [
                            {
                                "repeatCell": {
                                    "range": {
                                        "sheetId": sheet_id,
                                        "startRowIndex": 0,
                                        "endRowIndex": 1,
                                    },
                                    "cell": {
                                        "userEnteredFormat": {
                                            "textFormat": {"bold": True},
                                        }
                                    },
                                    "fields": "userEnteredFormat.textFormat.bold",
                                }
                            },
                            {
                                "updateSheetProperties": {
                                    "properties": {
                                        "sheetId": sheet_id,
                                        "gridProperties": {"frozenRowCount": 1},
                                    },
                                    "fields": "gridProperties.frozenRowCount",
                                }
                            },
                        ]
                    },
                ).execute()
            except Exception:
                # El formato visual es opcional; las cabeceras ya quedaron escritas.
                pass

    def _ensure_headers(self, spreadsheet_id: str, tab_name: str, sheet_id: int) -> list[str]:
        res = (
            self.sheets.spreadsheets()
            .values()
            .get(spreadsheetId=spreadsheet_id, range=f"'{tab_name}'!1:1")
            .execute()
        )
        values = res.get("values", [])
        existing_headers = [str(cell).strip() for cell in values[0]] if values else []

        if not existing_headers or all(not h for h in existing_headers):
            self._write_headers(spreadsheet_id, tab_name, sheet_id=sheet_id)
            return list(SHEET_HEADERS)

        missing = [h for h in SHEET_HEADERS if h not in existing_headers]
        if missing:
            updated_headers = existing_headers + missing
            end_col = col_idx_to_letter(len(updated_headers) - 1)
            self.sheets.spreadsheets().values().update(
                spreadsheetId=spreadsheet_id,
                range=f"'{tab_name}'!A1:{end_col}1",
                valueInputOption="RAW",
                body={"values": [updated_headers]},
            ).execute()
            return updated_headers

        return existing_headers

    def get_or_create_control_sheet(self, sauce_folder_id: str | None = None) -> ControlSheetContext:
        """Resuelve SAUCE_SHEET_ID, busca un Sheet existente en Lyra/Sauce o lo crea."""
        if self.sauce_sheet_id:
            sheet_id, tab_name = self._get_first_sheet_metadata(self.sauce_sheet_id)
            headers = self._ensure_headers(self.sauce_sheet_id, tab_name, sheet_id)
            return ControlSheetContext(
                spreadsheet_id=self.sauce_sheet_id,
                tab_name=tab_name,
                headers=headers,
                created_now=False,
            )

        resolved_sauce_id = sauce_folder_id or self.get_sauce_folder_id()
        existing_sheets = self._list_children(
            resolved_sauce_id,
            extra_query=f"mimeType = '{SPREADSHEET_MIME_TYPE}'",
            order_by="modifiedTime desc",
        )

        if existing_sheets:
            chosen = existing_sheets[0]
            for item in existing_sheets:
                lowered = str(item.get("name", "")).lower()
                if "sauce" in lowered or "control" in lowered or "publica" in lowered:
                    chosen = item
                    break
            spreadsheet_id = str(chosen["id"])
            sheet_id, tab_name = self._get_first_sheet_metadata(spreadsheet_id)
            headers = self._ensure_headers(spreadsheet_id, tab_name, sheet_id)
            return ControlSheetContext(
                spreadsheet_id=spreadsheet_id,
                tab_name=tab_name,
                headers=headers,
                created_now=False,
            )

        # No existe ningún Google Sheet en Lyra/Sauce: crearlo directamente en la carpeta Sauce.
        try:
            created_file = (
                self.drive.files()
                .create(
                    body={
                        "name": DEFAULT_SHEET_TITLE,
                        "mimeType": SPREADSHEET_MIME_TYPE,
                        "parents": [resolved_sauce_id],
                    },
                    fields="id, name",
                    supportsAllDrives=True,
                )
                .execute()
            )
        except Exception as exc:
            if "storageQuotaExceeded" in str(exc):
                raise RuntimeError(
                    "Google Drive rechazó la creación automática del Sheet porque la Service Account "
                    "no tiene cuota de almacenamiento en Mi Unidad. Crea una Hoja de cálculo vacía "
                    "manualmente dentro de Lyra/Sauce y coloca su ID en SAUCE_SHEET_ID."
                ) from exc
            raise
        spreadsheet_id = str(created_file["id"])
        sheet_id, tab_name = self._get_first_sheet_metadata(spreadsheet_id)
        self._write_headers(spreadsheet_id, tab_name, sheet_id=sheet_id)
        return ControlSheetContext(
            spreadsheet_id=spreadsheet_id,
            tab_name=tab_name,
            headers=list(SHEET_HEADERS),
            created_now=True,
        )

    def read_sheet_rows(self, ctx: ControlSheetContext) -> list[SheetRow]:
        """Lee todas las filas de datos del Google Sheet de control."""
        res = (
            self.sheets.spreadsheets()
            .values()
            .get(spreadsheetId=ctx.spreadsheet_id, range=f"'{ctx.tab_name}'!A:Z")
            .execute()
        )
        all_rows = res.get("values", [])
        if not all_rows:
            return []

        raw_headers = [str(h).strip() for h in all_rows[0]]
        if raw_headers:
            ctx.headers = raw_headers

        parsed_rows: list[SheetRow] = []
        for idx, raw_row in enumerate(all_rows[1:], start=2):
            if not any(str(cell).strip() for cell in raw_row):
                continue
            row_dict: dict[str, str] = {}
            for col_idx, header in enumerate(ctx.headers):
                if not header:
                    continue
                val = str(raw_row[col_idx]).strip() if col_idx < len(raw_row) else ""
                row_dict[header] = val
            parsed_rows.append(SheetRow(row_number=idx, values=row_dict))
        return parsed_rows

    def find_matching_row(
        self,
        rows: list[SheetRow],
        video: DriveVideoFile,
        target_date: date,
        total_videos_today: int = 1,
    ) -> SheetRow | None:
        """Empareja un archivo .mp4 con su fila correspondiente en el Sheet."""
        video_name_norm = _strip_accents(video.name).strip().lower()
        video_stem_norm = _strip_accents(Path(video.name).stem).strip().lower()
        video_title_norm = _strip_accents(video.title).strip().lower()
        is_generic_month_subfolder = bool(
            video.subfolder_name and is_month_folder_name(video.subfolder_name, target_date)
        )
        subfolder_norm = (
            ""
            if is_generic_month_subfolder
            else _strip_accents(video.subfolder_name or "").strip().lower()
        )

        # 1. Coincidencia exacta por Archivo_MP4 (sin tildes, con/sin ruta o .mp4, o subcarpeta)
        archivo_matches: list[SheetRow] = []
        for row in rows:
            archivo_norm = _strip_accents(row.get("Archivo_MP4")).strip().lower()
            if not archivo_norm:
                continue
            archivo_basename_norm = Path(archivo_norm).name
            archivo_stem_norm = Path(archivo_norm).stem
            if (
                archivo_norm == video_name_norm
                or archivo_basename_norm == video_name_norm
                or archivo_stem_norm == video_stem_norm
                or (subfolder_norm and archivo_norm == subfolder_norm)
            ):
                archivo_matches.append(row)

        if archivo_matches:
            for row in archivo_matches:
                row_date = normalize_date_str(
                    row.get("Fecha_Programada"), reference_year=target_date.year
                )
                if row_date == target_date:
                    return row
            for row in archivo_matches:
                row_date = normalize_date_str(
                    row.get("Fecha_Programada"), reference_year=target_date.year
                )
                if row_date is None:
                    return row
            return archivo_matches[0]

        # 2. Coincidencia por Titulo (o subcarpeta) + Fecha_Programada (o fecha vacía)
        for row in rows:
            row_title = _strip_accents(row.get("Titulo")).strip().lower()
            if not row_title:
                continue
            matches_title = row_title in {video_title_norm, video_stem_norm} or (
                bool(subfolder_norm) and row_title == subfolder_norm
            )
            if not matches_title:
                continue
            row_date = normalize_date_str(
                row.get("Fecha_Programada"), reference_year=target_date.year
            )
            if row_date is None or row_date == target_date:
                return row

        # 3. Respaldo si hay una sola fila sin Archivo_MP4 para esta fecha
        if total_videos_today == 1 or (
            video.day == target_date.day
            and video.month_short == MONTH_SHORT_ES[target_date.month]
        ):
            date_candidates = [
                row
                for row in rows
                if not row.get("Archivo_MP4")
                and normalize_date_str(
                    row.get("Fecha_Programada"), reference_year=target_date.year
                )
                == target_date
            ]
            if len(date_candidates) == 1:
                return date_candidates[0]

        return None

    def append_row_for_video(
        self,
        ctx: ControlSheetContext,
        video: DriveVideoFile,
        target_date: date,
        default_status: str = "Pendiente",
    ) -> SheetRow:
        """Agrega una fila nueva para un video encontrado en Drive sin registro previo."""
        row_values = {
            "Fecha_Programada": target_date.strftime("%Y-%m-%d"),
            "Titulo": video.title,
            "Archivo_MP4": video.name,
            "Copy_Descripcion": "",
            "Hashtags": "",
            "Tema_Pilar": "",
            "Tipo_Gancho": "",
            "Estado_IG": default_status,
            "Estado_FB": default_status,
            "Estado_TikTok": default_status,
            "URL_Publicacion": "",
            "Notas_Error": "",
        }
        ordered_row = [row_values.get(header, "") for header in ctx.headers]
        end_col = col_idx_to_letter(len(ctx.headers) - 1)
        resp = (
            self.sheets.spreadsheets()
            .values()
            .append(
                spreadsheetId=ctx.spreadsheet_id,
                range=f"'{ctx.tab_name}'!A:{end_col}",
                valueInputOption="RAW",
                insertDataOption="INSERT_ROWS",
                body={"values": [ordered_row]},
            )
            .execute()
        )
        updated_range = str(resp.get("updates", {}).get("updatedRange", ""))
        row_match = re.search(r"!(?:[A-Z]+)(\d+)", updated_range)
        if row_match:
            new_row_number = int(row_match.group(1))
        else:
            existing = self.read_sheet_rows(ctx)
            new_row_number = existing[-1].row_number if existing else 2
        return SheetRow(row_number=new_row_number, values=row_values)

    def update_row_fields(
        self,
        ctx: ControlSheetContext,
        row: SheetRow,
        updates: dict[str, str],
    ) -> None:
        """Actualiza celdas puntuales de una fila existente por nombre de columna."""
        if not updates:
            return

        data_payload: list[dict[str, Any]] = []
        for col_name, new_val in updates.items():
            if col_name not in ctx.headers:
                continue
            col_idx = ctx.headers.index(col_name)
            col_letter = col_idx_to_letter(col_idx)
            data_payload.append(
                {
                    "range": f"'{ctx.tab_name}'!{col_letter}{row.row_number}",
                    "values": [[new_val]],
                }
            )
            row.values[col_name] = new_val

        if not data_payload:
            return

        self.sheets.spreadsheets().values().batchUpdate(
            spreadsheetId=ctx.spreadsheet_id,
            body={
                "valueInputOption": "RAW",
                "data": data_payload,
            },
        ).execute()
