"""Pruebas unitarias y de integración (con mocks) para Sauce Autopublish."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import types
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch


def _install_dependency_stubs() -> None:
    """Inyecta stubs mínimos si requests o google-api no están instalados en el entorno local."""
    if "requests" not in sys.modules:
        req_mod = types.ModuleType("requests")

        class RequestException(Exception):
            pass

        class Session:
            def request(self, *args, **kwargs):
                raise NotImplementedError

            def post(self, *args, **kwargs):
                raise NotImplementedError

            def put(self, *args, **kwargs):
                raise NotImplementedError

            def get(self, *args, **kwargs):
                raise NotImplementedError

        req_mod.RequestException = RequestException
        req_mod.Session = Session
        req_mod.Response = object
        sys.modules["requests"] = req_mod

    if "google.oauth2.service_account" not in sys.modules:
        google_mod = sys.modules.setdefault("google", types.ModuleType("google"))
        oauth2_mod = types.ModuleType("google.oauth2")
        sa_mod = types.ModuleType("google.oauth2.service_account")

        class Credentials:
            @classmethod
            def from_service_account_info(cls, info, scopes=None):
                return {"info": info, "scopes": scopes}

            @classmethod
            def from_service_account_file(cls, filename, scopes=None):
                return {"filename": filename, "scopes": scopes}

        sa_mod.Credentials = Credentials
        oauth2_mod.service_account = sa_mod
        google_mod.oauth2 = oauth2_mod
        sys.modules["google.oauth2"] = oauth2_mod
        sys.modules["google.oauth2.service_account"] = sa_mod

    if "googleapiclient.discovery" not in sys.modules:
        gapi_mod = sys.modules.setdefault("googleapiclient", types.ModuleType("googleapiclient"))
        disc_mod = types.ModuleType("googleapiclient.discovery")
        http_mod = types.ModuleType("googleapiclient.http")

        def build(*args, **kwargs):
            return MagicMock()

        class MediaIoBaseDownload:
            def __init__(self, fd, request, chunksize=None):
                self.fd = fd
                self.request = request

            def next_chunk(self):
                self.fd.write(b"fake-mp4-bytes")
                return None, True

        disc_mod.build = build
        http_mod.MediaIoBaseDownload = MediaIoBaseDownload
        gapi_mod.discovery = disc_mod
        gapi_mod.http = http_mod
        sys.modules["googleapiclient.discovery"] = disc_mod
        sys.modules["googleapiclient.http"] = http_mod


_install_dependency_stubs()

import main  # noqa: E402
from src.drive_sheets import (  # noqa: E402
    DEFAULT_SHEET_TITLE,
    SHEET_HEADERS,
    DriveSheetsManager,
    DriveVideoFile,
    build_caption,
    col_idx_to_letter,
    get_month_folder_name,
    get_peru_date,
    is_inactive_platform_state,
    is_month_folder_name,
    is_pending,
    is_published,
    is_row_fully_published,
    matches_target_date,
    merge_publication_urls,
    normalize_date_str,
    parse_video_filename,
    parse_video_subfolder_name,
    subfolder_matches_month,
    update_error_notes,
)
from src.meta_publisher import (  # noqa: E402
    MetaPublishError,
    MetaPublisher,
    PublishResult,
    normalize_video_for_instagram,
    to_tmpfiles_direct_url,
)
from src.notifier import TelegramNotifier, VideoExecutionReport  # noqa: E402
from src.tiktok_publisher import (  # noqa: E402
    TikTokPublisher,
    calculate_tiktok_chunks,
)


class FakeResponse:
    """Respuesta HTTP mínima simulada para pruebas unitarias."""

    def __init__(self, status_code: int = 200, json_data=None, text: str = ""):
        self.status_code = status_code
        self._json_data = json_data
        self.text = text if text else (json.dumps(json_data) if json_data is not None else "")

    def json(self):
        if self._json_data is None:
            raise ValueError("No JSON")
        return self._json_data


class TestDriveSheetsHelpers(unittest.TestCase):
    def test_month_names_and_peru_date(self):
        d = get_peru_date("2026-12-08")
        self.assertEqual(d, date(2026, 12, 8))
        self.assertEqual(get_month_folder_name(d), "DICIEMBRE")
        self.assertEqual(get_month_folder_name(date(2026, 1, 15)), "ENERO")

    def test_parse_video_filename_formats(self):
        self.assertEqual(
            parse_video_filename("RELOJ - 8 DIC.mp4"),
            ("RELOJ", 8, "DIC"),
        )
        self.assertEqual(
            parse_video_filename("EL REFUGIO - PARTE 1 - 08 dic.MP4"),
            ("EL REFUGIO - PARTE 1", 8, "DIC"),
        )
        self.assertEqual(
            parse_video_filename("CALMA - 21 SET.mp4"),
            ("CALMA", 21, "SEP"),
        )
        self.assertIsNone(parse_video_filename("RELOJ - 8 DIC.mov"))
        self.assertIsNone(parse_video_filename("video_sin_fecha.mp4"))
        self.assertIsNone(parse_video_filename("RELOJ - 99 DIC.mp4"))

    def test_matches_target_date(self):
        self.assertTrue(matches_target_date("RELOJ - 8 DIC.mp4", date(2026, 12, 8)))
        self.assertTrue(matches_target_date("reloj - 08 dic.mp4", date(2026, 12, 8)))
        self.assertFalse(matches_target_date("RELOJ - 9 DIC.mp4", date(2026, 12, 8)))

    def test_parse_video_subfolder_and_month_match(self):
        self.assertEqual(
            parse_video_subfolder_name("- RELOJ - 8 DIC"),
            ("RELOJ", 8, "DIC"),
        )
        self.assertEqual(
            parse_video_subfolder_name("- TEMA - PARTE 2 - 10 dic"),
            ("TEMA - PARTE 2", 10, "DIC"),
        )
        self.assertEqual(
            parse_video_subfolder_name("- CALMA - 15 SET"),
            ("CALMA", 15, "SEP"),
        )
        self.assertTrue(subfolder_matches_month("- RELOJ - 8 DIC", date(2026, 12, 10)))
        self.assertTrue(subfolder_matches_month("ALGO DIC", date(2026, 12, 10)))
        self.assertFalse(subfolder_matches_month("- PASADO - 5 NOV", date(2026, 12, 10)))

    def test_is_pending_and_caption(self):
        self.assertTrue(is_pending("Pendiente"))
        self.assertTrue(is_pending("  pendiente "))
        self.assertFalse(is_pending("Publicado"))
        self.assertFalse(is_pending(""))
        self.assertFalse(is_pending(None))

        self.assertEqual(
            build_caption("Texto principal", "#sauce #poesia"),
            "Texto principal\n\n#sauce #poesia",
        )
        self.assertEqual(build_caption("", "", fallback_title="RELOJ"), "RELOJ")

    def test_date_normalization_and_helpers(self):
        self.assertEqual(normalize_date_str("2026-12-08"), date(2026, 12, 8))
        self.assertEqual(normalize_date_str("08/12/2026"), date(2026, 12, 8))
        self.assertEqual(normalize_date_str("8 DIC", reference_year=2026), date(2026, 12, 8))
        self.assertEqual(col_idx_to_letter(0), "A")
        self.assertEqual(col_idx_to_letter(11), "L")
        self.assertEqual(col_idx_to_letter(26), "AA")

        merged = merge_publication_urls("IG: https://ig.test/1", "FB", "https://fb.test/2")
        self.assertIn("IG: https://ig.test/1", merged)
        self.assertIn("FB: https://fb.test/2", merged)
        merged2 = merge_publication_urls(merged, "IG", "https://ig.test/nuevo")
        self.assertNotIn("https://ig.test/1", merged2)
        self.assertIn("IG: https://ig.test/nuevo", merged2)

        notes = update_error_notes("", "FB", "Token expirado", timestamp_str="2026-12-08 18:00")
        self.assertIn("[FB] (2026-12-08 18:00) Token expirado", notes)
        notes_cleared = update_error_notes(notes, "FB", None, timestamp_str="2026-12-08 18:05")
        self.assertEqual(notes_cleared, "")

    def test_is_month_folder_name_and_flexible_filenames(self):
        dec_date = date(2026, 12, 11)
        self.assertTrue(is_month_folder_name("DICIEMBRE", dec_date))
        self.assertTrue(is_month_folder_name("diciembre", dec_date))
        self.assertTrue(is_month_folder_name("DICIEMBRE 2026", dec_date))
        self.assertFalse(is_month_folder_name("ENERO", dec_date))
        self.assertTrue(is_month_folder_name("ENERO", date(2026, 1, 5)))
        self.assertTrue(is_month_folder_name("SETIEMBRE", date(2026, 9, 15)))
        self.assertTrue(subfolder_matches_month("DICIEMBRE", dec_date))

        self.assertEqual(
            parse_video_filename("TRÁFICO - RELOJ - 11 DIC.mp4"),
            ("TRÁFICO - RELOJ", 11, "DIC"),
        )
        self.assertEqual(
            parse_video_filename("video_11_dic_final.mp4"),
            ("video final", 11, "DIC"),
        )
        self.assertEqual(
            parse_video_filename("11 Diciembre reloj.mp4"),
            ("reloj", 11, "DIC"),
        )
        self.assertEqual(
            parse_video_filename("2026-12-11_reel.mp4"),
            ("reel", 11, "DIC"),
        )
        self.assertEqual(
            parse_video_filename("11-12-2026_clip.mp4"),
            ("clip", 11, "DIC"),
        )
        self.assertTrue(matches_target_date("TRÁFICO - RELOJ - 11 DIC.mp4", dec_date))
        self.assertTrue(matches_target_date("video_11_dic_final.mp4", dec_date))
        self.assertTrue(matches_target_date("11 Diciembre reloj.mp4", dec_date))
        self.assertTrue(matches_target_date("2026-12-11_reel.mp4", dec_date))
        self.assertTrue(matches_target_date("11-12-2026_clip.mp4", dec_date))

    def test_published_state_and_row_fully_published_helpers(self):
        from src.drive_sheets import SheetRow

        self.assertTrue(is_published("Publicado"))
        self.assertTrue(is_published(" publicado "))
        self.assertFalse(is_published("Pendiente"))
        self.assertFalse(is_published("Error"))
        self.assertFalse(is_published(""))

        for inactive in ("", "-", "N/A", "na", "No aplica", "Omitido", "Desactivada", "skip"):
            self.assertTrue(is_inactive_platform_state(inactive))
        self.assertFalse(is_inactive_platform_state("Publicado"))
        self.assertFalse(is_inactive_platform_state("Pendiente"))

        # 3/3 Publicado -> True
        row_all = SheetRow(
            row_number=2,
            values={
                "Estado_IG": "Publicado",
                "Estado_FB": "publicado",
                "Estado_TikTok": "Publicado ",
            },
        )
        self.assertTrue(is_row_fully_published(row_all))

        # Redes inactivas + activas Publicado -> True
        row_partial_active = SheetRow(
            row_number=3,
            values={
                "Estado_IG": "Publicado",
                "Estado_FB": "N/A",
                "Estado_TikTok": "Omitido",
            },
        )
        self.assertTrue(is_row_fully_published(row_partial_active))

        # Una en Pendiente -> False
        row_pending = SheetRow(
            row_number=4,
            values={
                "Estado_IG": "Publicado",
                "Estado_FB": "Pendiente",
                "Estado_TikTok": "Omitido",
            },
        )
        self.assertFalse(is_row_fully_published(row_pending))

        # Una en Error -> False
        row_error = SheetRow(
            row_number=5,
            values={
                "Estado_IG": "Publicado",
                "Estado_FB": "Error",
                "Estado_TikTok": "Publicado",
            },
        )
        self.assertFalse(is_row_fully_published(row_error))

        # Todas inactivas o vacías -> False
        row_inactive = SheetRow(
            row_number=6,
            values={
                "Estado_IG": "",
                "Estado_FB": "No aplica",
                "Estado_TikTok": "-",
            },
        )
        self.assertFalse(is_row_fully_published(row_inactive))

        # Cabeceras parciales (solo Estado_IG y Estado_FB en el Sheet)
        row_headers = SheetRow(
            row_number=7,
            values={
                "Estado_IG": "Publicado",
                "Estado_FB": "Publicado",
                "Estado_TikTok": "Pendiente",
            },
        )
        self.assertTrue(
            is_row_fully_published(
                row_headers,
                available_headers=["Fecha_Programada", "Titulo", "Estado_IG", "Estado_FB"],
            )
        )


class TestDriveSheetsManager(unittest.TestCase):
    def _build_manager(
        self,
        *,
        sauce_sheet_id: str | None = None,
        sauce_videos_folder_id: str | None = None,
        sauce_published_folder_id: str | None = None,
    ):
        drive = MagicMock()
        sheets = MagicMock()
        mgr = DriveSheetsManager(
            lyra_root_folder_id="lyra-root-id",
            credentials_json='{"type": "service_account"}',
            sauce_sheet_id=sauce_sheet_id,
            sauce_videos_folder_id=sauce_videos_folder_id,
            sauce_published_folder_id=sauce_published_folder_id,
            drive_service=drive,
            sheets_service=sheets,
        )
        return mgr, drive, sheets

    def test_get_or_create_uses_explicit_sauce_sheet_id(self):
        mgr, drive, sheets = self._build_manager(
            sauce_sheet_id="https://docs.google.com/spreadsheets/d/sheet-explicit-123/edit?gid=0#gid=0"
        )
        sheets.spreadsheets().get().execute.return_value = {
            "sheets": [{"properties": {"sheetId": 0, "title": "Hoja 1"}}]
        }
        sheets.spreadsheets().values().get().execute.return_value = {"values": [SHEET_HEADERS]}

        ctx = mgr.get_or_create_control_sheet("sauce-folder-id")
        self.assertEqual(ctx.spreadsheet_id, "sheet-explicit-123")
        self.assertEqual(ctx.tab_name, "Hoja 1")
        self.assertFalse(ctx.created_now)
        drive.files().list.assert_not_called()
        drive.files().create.assert_not_called()

    def test_get_or_create_finds_existing_sheet_in_sauce(self):
        mgr, drive, sheets = self._build_manager(sauce_sheet_id=None)
        drive.files().list().execute.return_value = {
            "files": [{"id": "existing-sheet-99", "name": "Control_Publicaciones_Sauce"}]
        }
        sheets.spreadsheets().get().execute.return_value = {
            "sheets": [{"properties": {"sheetId": 0, "title": "Programacion"}}]
        }
        sheets.spreadsheets().values().get().execute.return_value = {"values": [SHEET_HEADERS]}

        ctx = mgr.get_or_create_control_sheet("sauce-folder-id")
        self.assertEqual(ctx.spreadsheet_id, "existing-sheet-99")
        self.assertEqual(ctx.tab_name, "Programacion")
        self.assertFalse(ctx.created_now)
        drive.files().create.assert_not_called()

    def test_get_or_create_auto_creates_sheet_with_exact_headers(self):
        mgr, drive, sheets = self._build_manager(sauce_sheet_id=None)
        drive.files().list().execute.return_value = {"files": []}
        drive.files().create().execute.return_value = {
            "id": "new-sheet-01",
            "name": DEFAULT_SHEET_TITLE,
        }
        sheets.spreadsheets().get().execute.return_value = {
            "sheets": [{"properties": {"sheetId": 0, "title": "Sheet1"}}]
        }

        ctx = mgr.get_or_create_control_sheet("sauce-folder-id")
        self.assertEqual(ctx.spreadsheet_id, "new-sheet-01")
        self.assertTrue(ctx.created_now)
        self.assertEqual(ctx.headers, SHEET_HEADERS)

        create_call = drive.files().create.call_args.kwargs["body"]
        self.assertEqual(create_call["parents"], ["sauce-folder-id"])
        update_call = sheets.spreadsheets().values().update.call_args.kwargs
        self.assertEqual(update_call["body"]["values"], [SHEET_HEADERS])

    def test_find_videos_for_date_filters_month_and_day(self):
        mgr, drive, _ = self._build_manager(
            sauce_videos_folder_id="https://drive.google.com/drive/u/1/folders/10mLCIhtAcfpjot9Ncz38Gldtzr-3HBK9"
        )
        drive.files().list().execute.side_effect = [
            {
                "files": [
                    {"id": "sub-1", "name": "- RELOJ - 8 DIC"},
                    {"id": "sub-2", "name": "- LUZ - 10 DIC"},
                    {"id": "sub-3", "name": "- PASADO - 5 NOV"},
                ]
            },
            {
                "files": [
                    {"id": "v1", "name": "final.mp4", "size": "12345"},
                    {"id": "v-txt", "name": "guion.txt", "size": "10"},
                ]
            },
            {
                "files": [
                    {"id": "v2", "name": "LUZ_render.MP4", "size": "999"},
                ]
            },
        ]

        videos = mgr.find_videos_for_date(date(2026, 12, 10))
        self.assertEqual(len(videos), 2)
        self.assertEqual(videos[0].file_id, "v1")
        self.assertEqual(videos[0].title, "RELOJ")
        self.assertEqual(videos[0].day, 8)
        self.assertEqual(videos[0].subfolder_name, "- RELOJ - 8 DIC")
        self.assertEqual(videos[1].file_id, "v2")
        self.assertEqual(videos[1].title, "LUZ")
        self.assertEqual(videos[1].day, 10)
        self.assertEqual(videos[1].subfolder_name, "- LUZ - 10 DIC")
        first_query = drive.files().list.call_args_list[1].kwargs["q"]
        self.assertIn("10mLCIhtAcfpjot9Ncz38Gldtzr-3HBK9", first_query)

    def test_find_videos_fallback_to_sauce_folder_without_months(self):
        mgr, drive, _ = self._build_manager(sauce_videos_folder_id=None)
        drive.files().list().execute.side_effect = [
            {"files": [{"id": "sauce-1", "name": "Sauce"}]},
            {"files": [{"id": "sub-1", "name": "- RELOJ - 10 DIC"}]},
            {"files": [{"id": "v1", "name": "video_final.mp4", "size": "12345"}]},
        ]
        videos = mgr.find_videos_for_date(date(2026, 12, 10))
        self.assertEqual(len(videos), 1)
        self.assertEqual(videos[0].file_id, "v1")
        self.assertEqual(videos[0].subfolder_name, "- RELOJ - 10 DIC")

    def test_find_videos_supports_full_month_folder_and_loose_mp4s(self):
        from src.drive_sheets import FOLDER_MIME_TYPE

        mgr, drive, _ = self._build_manager(sauce_videos_folder_id="videos-root")
        drive.files().list().execute.side_effect = [
            # Hijos directos de videos-root: archivo suelto, DICIEMBRE y NOVIEMBRE
            {
                "files": [
                    {
                        "id": "v-loose",
                        "name": "suelto_sin_patron.mp4",
                        "mimeType": "video/mp4",
                        "size": "100",
                    },
                    {
                        "id": "folder-dic",
                        "name": "DICIEMBRE",
                        "mimeType": FOLDER_MIME_TYPE,
                    },
                    {
                        "id": "folder-nov",
                        "name": "NOVIEMBRE",
                        "mimeType": FOLDER_MIME_TYPE,
                    },
                ]
            },
            # Hijos de DICIEMBRE: 2 .mp4 y 1 subcarpeta anidada
            {
                "files": [
                    {
                        "id": "v-trafico",
                        "name": "TRÁFICO - RELOJ - 11 DIC.mp4",
                        "mimeType": "video/mp4",
                        "size": "200",
                    },
                    {
                        "id": "v-arb",
                        "name": "mi_video_cualquiera.mp4",
                        "mimeType": "video/mp4",
                        "size": "300",
                    },
                    {
                        "id": "sub-nested",
                        "name": "- EXTRA - 11 DIC",
                        "mimeType": FOLDER_MIME_TYPE,
                    },
                ]
            },
            # Hijos de subcarpeta anidada "- EXTRA - 11 DIC"
            {
                "files": [
                    {
                        "id": "v-nested",
                        "name": "render.mp4",
                        "mimeType": "video/mp4",
                        "size": "400",
                    }
                ]
            },
        ]

        videos = mgr.find_videos_for_date(date(2026, 12, 11))
        self.assertEqual(len(videos), 4)
        self.assertEqual(
            [v.file_id for v in videos],
            ["v-loose", "v-trafico", "v-arb", "v-nested"],
        )
        self.assertIsNone(videos[0].subfolder_name)
        self.assertEqual(videos[1].subfolder_name, "DICIEMBRE")
        self.assertEqual(videos[1].day, 11)
        self.assertEqual(videos[1].month_short, "DIC")
        self.assertEqual(videos[2].title, "mi_video_cualquiera")
        self.assertIsNone(videos[2].day)
        self.assertEqual(videos[3].subfolder_name, "- EXTRA - 11 DIC")
        self.assertEqual(videos[3].title, "EXTRA")
        # 1 llamada de setup del mock + 3 listados reales (root, DICIEMBRE, - EXTRA - 11 DIC); nunca NOVIEMBRE
        self.assertEqual(drive.files().list.call_count, 4)

    def test_find_matching_row_accent_insensitive_and_arbitrary_filename(self):
        from src.drive_sheets import SheetRow

        mgr, _, _ = self._build_manager()
        target = date(2026, 12, 11)

        row_no_accents = SheetRow(
            row_number=2,
            values={"Fecha_Programada": "2026-12-11", "Archivo_MP4": "TRAFICO - RELOJ - 11 DIC.mp4"},
        )
        vid_accented = DriveVideoFile(
            file_id="v1",
            name="TRÁFICO - RELOJ - 11 DIC.mp4",
            title="TRÁFICO - RELOJ",
            day=11,
            month_short="DIC",
            subfolder_name="DICIEMBRE",
        )
        self.assertIs(mgr.find_matching_row([row_no_accents], vid_accented, target), row_no_accents)

        row_with_folder = SheetRow(
            row_number=3,
            values={
                "Fecha_Programada": "2026-12-11",
                "Archivo_MP4": "DICIEMBRE/TRÁFICO - RELOJ - 11 DIC.mp4",
            },
        )
        self.assertIs(mgr.find_matching_row([row_with_folder], vid_accented, target), row_with_folder)

        row_arb = SheetRow(
            row_number=4,
            values={"Fecha_Programada": "2026-12-11", "Archivo_MP4": "clip_sin_fecha.mp4"},
        )
        vid_arb = DriveVideoFile(
            file_id="v2",
            name="clip_sin_fecha.mp4",
            title="clip_sin_fecha",
            day=None,
            month_short="DIC",
            subfolder_name="DICIEMBRE",
        )
        self.assertIs(mgr.find_matching_row([row_arb], vid_arb, target, total_videos_today=2), row_arb)

        row_empty_archivo = SheetRow(
            row_number=5,
            values={"Fecha_Programada": "2026-12-11", "Titulo": "Otro", "Archivo_MP4": ""},
        )
        self.assertIs(
            mgr.find_matching_row([row_empty_archivo], vid_accented, target, total_videos_today=3),
            row_empty_archivo,
        )

    def test_get_published_folder_id_uses_explicit_id_or_url(self):
        mgr_id, drive_id, _ = self._build_manager(sauce_published_folder_id="pub-direct-123")
        self.assertEqual(mgr_id.get_published_folder_id(), "pub-direct-123")
        drive_id.files().get.assert_not_called()

        mgr_url, _, _ = self._build_manager(
            sauce_published_folder_id="https://drive.google.com/drive/folders/pub-from-url-456?usp=sharing"
        )
        self.assertEqual(mgr_url.get_published_folder_id(), "pub-from-url-456")

    def test_get_published_folder_id_finds_sibling_under_contenido_parent(self):
        mgr, drive, _ = self._build_manager(sauce_videos_folder_id="videos-pendientes-id")
        drive.files().get().execute.return_value = {
            "id": "videos-pendientes-id",
            "name": "POR_PUBLICAR",
            "parents": ["contenido-parent-id"],
        }
        drive.files().list().execute.return_value = {
            "files": [
                {"id": "videos-pendientes-id", "name": "POR_PUBLICAR"},
                {"id": "pub-sibling-id", "name": "PUBLICADOS"},
            ]
        }

        resolved = mgr.get_published_folder_id()
        self.assertEqual(resolved, "pub-sibling-id")
        # Cacheado en segunda llamada
        self.assertEqual(mgr.get_published_folder_id(), "pub-sibling-id")
        self.assertEqual(drive.files().list.call_count, 2)  # 1 del mock setup + 1 real

    def test_get_published_folder_id_fallback_contenido_and_not_found(self):
        mgr, drive, _ = self._build_manager(sauce_videos_folder_id="videos-id")
        drive.files().get().execute.return_value = {
            "id": "videos-id",
            "name": "VIDEOS",
            "parents": [],
        }
        drive.files().list().execute.side_effect = [
            # get_sauce_folder_id dentro de lyra-root-id
            {"files": [{"id": "sauce-id", "name": "Sauce"}]},
            # buscar CONTENIDO dentro de sauce-id
            {"files": [{"id": "contenido-id", "name": "CONTENIDO"}]},
            # buscar PUBLICADOS dentro de contenido-id
            {"files": [{"id": "pub-fallback-id", "name": "PUBLICADOS"}]},
        ]
        self.assertEqual(mgr.get_published_folder_id(), "pub-fallback-id")

        mgr_missing, drive_missing, _ = self._build_manager(sauce_videos_folder_id="videos-id")
        drive_missing.files().get().execute.return_value = {
            "id": "videos-id",
            "name": "VIDEOS",
            "parents": ["contenido-id"],
        }
        drive_missing.files().list().execute.return_value = {"files": []}
        with self.assertRaises(FileNotFoundError):
            mgr_missing.get_published_folder_id()

    def test_move_file_to_folder_and_idempotency(self):
        mgr, drive, _ = self._build_manager(sauce_published_folder_id="pub-dest-id")
        drive.files().get().execute.return_value = {
            "id": "vid-1",
            "name": "RELOJ.mp4",
            "parents": ["old-parent-1"],
        }
        drive.files().update().execute.return_value = {
            "id": "vid-1",
            "parents": ["pub-dest-id"],
        }

        # Se resuelve nombre de carpeta destino cuando viene de SAUCE_PUBLISHED_FOLDER_ID
        drive.files().get().execute.side_effect = [
            {"id": "vid-1", "name": "RELOJ.mp4", "parents": ["old-parent-1"]},
            {"name": "PUBLICADOS"},
        ]
        dest_name = mgr.move_video_to_published_folder("vid-1")
        self.assertEqual(dest_name, "PUBLICADOS")
        update_kwargs = drive.files().update.call_args.kwargs
        self.assertEqual(update_kwargs["fileId"], "vid-1")
        self.assertEqual(update_kwargs["addParents"], "pub-dest-id")
        self.assertEqual(update_kwargs["removeParents"], "old-parent-1")
        self.assertTrue(update_kwargs["supportsAllDrives"])

        # Si ya tiene como único padre a pub-dest-id, es idempotente y no llama update
        drive.files().update.reset_mock()
        drive.files().get().execute.side_effect = [
            {"id": "vid-1", "name": "RELOJ.mp4", "parents": ["pub-dest-id"]},
        ]
        self.assertIsNone(mgr.move_video_to_published_folder("vid-1"))
        drive.files().update.assert_not_called()


class TestMetaPublisher(unittest.TestCase):
    def _make_fake_normalizer(self, content: bytes = b"normalized-bytes"):
        created_paths: list[Path] = []

        def _fake_normalize(input_path: Path, output_path: Path | None = None) -> Path:
            out = output_path or (input_path.parent / f"{input_path.stem}_output_ig.mp4")
            out.write_bytes(content)
            created_paths.append(out)
            return out

        return _fake_normalize, created_paths

    def test_normalize_video_for_instagram_builds_exact_ffmpeg_command_and_handles_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            input_path = Path(tmp) / "EP2 - CLARA - 18 DIC.mp4"
            input_path.write_bytes(b"original-video-data")
            explicit_out = Path(tmp) / "output_ig.mp4"

            captured_cmds: list[list[str]] = []

            def _fake_run_ok(cmd, capture_output, text, check, timeout):
                captured_cmds.append(cmd)
                Path(cmd[-1]).write_bytes(b"normalized-mp4-data")
                res = MagicMock()
                res.returncode = 0
                res.stderr = ""
                return res

            with patch("src.meta_publisher.subprocess.run", side_effect=_fake_run_ok):
                out_path = normalize_video_for_instagram(input_path, explicit_out)

            self.assertEqual(out_path, explicit_out)
            self.assertTrue(out_path.exists())
            self.assertEqual(
                captured_cmds[0],
                [
                    "ffmpeg",
                    "-y",
                    "-i",
                    str(input_path),
                    "-c:v",
                    "libx264",
                    "-profile:v",
                    "high",
                    "-level",
                    "4.1",
                    "-pix_fmt",
                    "yuv420p",
                    "-vf",
                    "scale='min(1080,iw)':-2",
                    "-r",
                    "30",
                    "-b:v",
                    "5M",
                    "-maxrate",
                    "6M",
                    "-bufsize",
                    "10M",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "128k",
                    "-ar",
                    "48000",
                    "-ac",
                    "2",
                    "-movflags",
                    "+faststart",
                    str(explicit_out),
                ],
            )

            # Si ffmpeg falla, borra el temporal creado y lanza MetaPublishError
            def _fake_run_fail(cmd, capture_output, text, check, timeout):
                Path(cmd[-1]).write_bytes(b"partial")
                res = MagicMock()
                res.returncode = 1
                res.stderr = "Invalid data found when processing input"
                return res

            with patch("src.meta_publisher.subprocess.run", side_effect=_fake_run_fail):
                with self.assertRaises(MetaPublishError) as ctx:
                    normalize_video_for_instagram(input_path)

            self.assertIn("ffmpeg falló", str(ctx.exception))
            self.assertIn("Invalid data found", str(ctx.exception))
            remaining_outputs = list(Path(tmp).glob("*_output_ig.mp4"))
            self.assertEqual(remaining_outputs, [])

    def test_publish_instagram_reel_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            video_path = Path(tmp) / "RELOJ - 8 DIC.mp4"
            video_path.write_bytes(b"0123456789")
            fake_norm, created_paths = self._make_fake_normalizer(b"0123456789")

            session = MagicMock()
            session.request.side_effect = [
                FakeResponse(
                    200,
                    {
                        "id": "ig-container-1",
                        "uri": "https://rupload.facebook.com/ig-api-upload/v22.0/ig-container-1",
                    },
                ),
                FakeResponse(200, {"status_code": "IN_PROGRESS"}),
                FakeResponse(200, {"status_code": "FINISHED"}),
                FakeResponse(200, {"id": "ig-media-777"}),
                FakeResponse(200, {"permalink": "https://www.instagram.com/reel/ABC/"}),
            ]
            session.post.return_value = FakeResponse(200, {"success": True})

            pub = MetaPublisher(
                ig_user_id="17841400000000",
                fb_page_id="999999",
                ig_access_token="ig-tok",
                fb_page_access_token="fb-tok",
                poll_interval=1,
                session=session,
            )
            with patch(
                "src.meta_publisher.normalize_video_for_instagram",
                side_effect=fake_norm,
            ) as norm_mock, patch("src.meta_publisher.time.sleep", return_value=None):
                res = pub.publish_instagram_reel(video_path, "Hola mundo #sauce")

            self.assertTrue(res.success)
            self.assertEqual(res.url, "https://www.instagram.com/reel/ABC/")
            norm_mock.assert_called_once_with(video_path)
            self.assertEqual(len(created_paths), 1)
            self.assertFalse(created_paths[0].exists())

            init_call = session.request.call_args_list[0]
            self.assertEqual(init_call.kwargs["data"]["upload_type"], "resumable")
            self.assertEqual(init_call.kwargs["data"]["media_type"], "REELS")
            self.assertNotIn("video_url", init_call.kwargs["data"])

            rupload_call = session.post.call_args
            self.assertEqual(
                rupload_call.args[0],
                "https://rupload.facebook.com/ig-api-upload/v22.0/ig-container-1",
            )
            self.assertEqual(
                rupload_call.kwargs["headers"],
                {
                    "Authorization": "OAuth ig-tok",
                    "offset": "0",
                    "file_size": "10",
                    "Content-Type": "application/octet-stream",
                },
            )

    def test_publish_instagram_reel_fallback_rupload_uri(self):
        with tempfile.TemporaryDirectory() as tmp:
            video_path = Path(tmp) / "fallback.mp4"
            video_path.write_bytes(b"12345")
            fake_norm, created_paths = self._make_fake_normalizer(b"12345")

            session = MagicMock()
            session.request.side_effect = [
                FakeResponse(200, {"id": "ig-container-only-id"}),
                FakeResponse(200, {"status_code": "FINISHED"}),
                FakeResponse(200, {"id": "ig-media-888"}),
                FakeResponse(200, {"permalink": "https://www.instagram.com/reel/DEF/"}),
            ]
            session.post.return_value = FakeResponse(200, {"success": True})

            pub = MetaPublisher(
                ig_user_id="17841400000000",
                ig_access_token="ig-tok-fallback",
                api_version="v22.0",
                poll_interval=1,
                session=session,
            )
            with patch(
                "src.meta_publisher.normalize_video_for_instagram",
                side_effect=fake_norm,
            ):
                res = pub.publish_instagram_reel(video_path, "Fallback URI")

            self.assertTrue(res.success)
            self.assertFalse(created_paths[0].exists())
            rupload_call = session.post.call_args
            self.assertEqual(
                rupload_call.args[0],
                "https://rupload.facebook.com/ig-api-upload/v22.0/ig-container-only-id",
            )
            self.assertEqual(
                rupload_call.kwargs["headers"],
                {
                    "Authorization": "OAuth ig-tok-fallback",
                    "offset": "0",
                    "file_size": "5",
                    "Content-Type": "application/octet-stream",
                },
            )

    def test_publish_instagram_reel_logs_full_error_response_with_subcode_and_user_msg(self):
        import contextlib
        import io

        with tempfile.TemporaryDirectory() as tmp:
            video_path = Path(tmp) / "bad_codec.mp4"
            video_path.write_bytes(b"abcdef")
            fake_norm, created_paths = self._make_fake_normalizer(b"abcdef")
            log_file = Path(tmp) / "logs" / "meta_ig.log"
            secret_tok = "IG_SUPER_SECRET_TOKEN_123"
            error_payload = {
                "error": {
                    "message": f"Invalid video codec with token {secret_tok}",
                    "type": "OAuthException",
                    "code": 36000,
                    "error_subcode": 2207052,
                    "error_user_title": "Formato de video no compatible",
                    "error_user_msg": "El archivo debe usar códec H.264 y audio AAC.",
                    "fbtrace_id": "TRACE_ABC_999",
                }
            }
            raw_body = json.dumps(error_payload, ensure_ascii=False)

            session = MagicMock()
            session.request.return_value = FakeResponse(400, error_payload, text=raw_body)

            pub = MetaPublisher(
                ig_user_id="17841400000000",
                ig_access_token=secret_tok,
                session=session,
                error_log_path=log_file,
            )
            stdout_buf = io.StringIO()
            with patch(
                "src.meta_publisher.normalize_video_for_instagram",
                side_effect=fake_norm,
            ), contextlib.redirect_stdout(stdout_buf):
                res = pub.publish_instagram_reel(video_path, "Caption de prueba")

            self.assertFalse(res.success)
            self.assertFalse(created_paths[0].exists())
            self.assertIsNotNone(res.error)
            self.assertIn("error_subcode=2207052", res.error or "")
            self.assertIn("El archivo debe usar códec H.264 y audio AAC.", res.error or "")
            self.assertIn("TRACE_ABC_999", res.error or "")
            self.assertNotIn(secret_tok, res.error or "")

            expected_sanitized_raw = raw_body.replace(secret_tok, "***")
            self.assertIn(expected_sanitized_raw, res.error or "")

            printed = stdout_buf.getvalue()
            self.assertIn("error_subcode=2207052", printed)
            self.assertIn("error_user_msg=El archivo debe usar códec H.264 y audio AAC.", printed)
            self.assertIn(expected_sanitized_raw, printed)
            self.assertNotIn(secret_tok, printed)

            self.assertTrue(log_file.exists())
            saved_log = log_file.read_text(encoding="utf-8")
            self.assertIn("error_subcode=2207052", saved_log)
            self.assertIn("error_user_msg=El archivo debe usar códec H.264 y audio AAC.", saved_log)
            self.assertIn(expected_sanitized_raw, saved_log)
            self.assertNotIn(secret_tok, saved_log)
            self.assertEqual(pub.last_error_response, expected_sanitized_raw)

    def test_publish_instagram_reel_logs_full_rupload_debug_info_and_container_status(self):
        import contextlib
        import io

        with tempfile.TemporaryDirectory() as tmp:
            video_path = Path(tmp) / "rupload_fail.mp4"
            video_path.write_bytes(b"0123456789")
            fake_norm, created_paths = self._make_fake_normalizer(b"0123456789")
            log_file = Path(tmp) / "meta_rupload.log"

            rupload_error_payload = {
                "debug_info": {
                    "retriable": False,
                    "type": "ProcessingFailedError",
                    "message": "Request processing failed",
                }
            }
            rupload_raw = json.dumps(rupload_error_payload)
            status_payload = {
                "status_code": "ERROR",
                "status": "Error: Video codec not supported (2207077)",
            }
            status_raw = json.dumps(status_payload)

            session = MagicMock()
            session.request.side_effect = [
                FakeResponse(
                    200,
                    {
                        "id": "ig-container-fail-1",
                        "uri": "https://rupload.facebook.com/ig-api-upload/v22.0/ig-container-fail-1",
                    },
                ),
                FakeResponse(200, status_payload, text=status_raw),
            ]
            session.post.return_value = FakeResponse(400, rupload_error_payload, text=rupload_raw)

            pub = MetaPublisher(
                ig_user_id="17841400000000",
                ig_access_token="ig-tok-secret",
                session=session,
                error_log_path=log_file,
            )
            stdout_buf = io.StringIO()
            with patch(
                "src.meta_publisher.normalize_video_for_instagram",
                side_effect=fake_norm,
            ), contextlib.redirect_stdout(stdout_buf):
                res = pub.publish_instagram_reel(video_path, "Prueba rupload")

            self.assertFalse(res.success)
            self.assertFalse(created_paths[0].exists())
            rupload_call = session.post.call_args_list[0]
            self.assertEqual(
                rupload_call.kwargs["headers"],
                {
                    "Authorization": "OAuth ig-tok-secret",
                    "offset": "0",
                    "file_size": "10",
                    "Content-Type": "application/octet-stream",
                },
            )
            self.assertIn("ProcessingFailedError", res.error or "")
            self.assertIn("Request processing failed", res.error or "")
            self.assertIn(rupload_raw, res.error or "")
            self.assertIn(status_raw, res.error or "")
            self.assertNotIn("ig-tok-secret", res.error or "")

            printed = stdout_buf.getvalue()
            self.assertIn("ig_rupload_binary", printed)
            self.assertIn(rupload_raw, printed)
            self.assertIn("ig_rupload_error_container_status", printed)
            self.assertIn(status_raw, printed)

            saved_log = log_file.read_text(encoding="utf-8")
            self.assertIn(rupload_raw, saved_log)
            self.assertIn(status_raw, saved_log)

    def test_wait_for_ig_container_logs_full_error_status(self):
        import contextlib
        import io

        with tempfile.TemporaryDirectory() as tmp:
            log_file = Path(tmp) / "container_err.log"
            status_payload = {
                "id": "ig-container-err",
                "status_code": "ERROR",
                "status": "Error: Media download has failed. The media URI doesn't meet our requirements.",
            }
            status_raw = json.dumps(status_payload)

            session = MagicMock()
            session.request.return_value = FakeResponse(200, status_payload, text=status_raw)

            pub = MetaPublisher(
                ig_user_id="17841400000000",
                ig_access_token="ig-tok",
                poll_interval=1,
                session=session,
                error_log_path=log_file,
            )
            stdout_buf = io.StringIO()
            with contextlib.redirect_stdout(stdout_buf):
                with self.assertRaises(Exception) as ctx:
                    pub._wait_for_ig_container("ig-container-err", "ig-tok")

            err_text = str(ctx.exception)
            self.assertIn("ig-container-err", err_text)
            self.assertIn(status_raw, err_text)
            self.assertIn(status_raw, stdout_buf.getvalue())
            self.assertIn(status_raw, log_file.read_text(encoding="utf-8"))

    def test_to_tmpfiles_direct_url_variants(self):
        self.assertEqual(
            to_tmpfiles_direct_url("http://tmpfiles.org/12345/reel.mp4"),
            "https://tmpfiles.org/dl/12345/reel.mp4",
        )
        self.assertEqual(
            to_tmpfiles_direct_url("https://tmpfiles.org/999/video.mp4"),
            "https://tmpfiles.org/dl/999/video.mp4",
        )
        self.assertEqual(
            to_tmpfiles_direct_url("https://tmpfiles.org/dl/999/video.mp4"),
            "https://tmpfiles.org/dl/999/video.mp4",
        )
        with self.assertRaises(MetaPublishError):
            to_tmpfiles_direct_url("")

    def test_publish_instagram_reel_recovers_when_rupload_400_processing_failed_but_container_in_progress(self):
        with tempfile.TemporaryDirectory() as tmp:
            video_path = Path(tmp) / "EP2 - CLARA - 18 DIC.mp4"
            video_path.write_bytes(b"0123456789")
            fake_norm, created_paths = self._make_fake_normalizer(b"0123456789")

            rupload_err = {
                "debug_info": {
                    "retriable": False,
                    "type": "ProcessingFailedError",
                    "message": "Request processing failed",
                }
            }
            session = MagicMock()
            session.request.side_effect = [
                # 1. Crear contenedor resumable
                FakeResponse(
                    200,
                    {
                        "id": "ig-cont-rec",
                        "uri": "https://rupload.facebook.com/ig-api-upload/v22.0/ig-cont-rec",
                    },
                ),
                # 2. Diagnóstico tras HTTP 400 -> IN_PROGRESS
                FakeResponse(200, {"status_code": "IN_PROGRESS"}),
                # 3. media_publish (tras _wait_for_ig_container FINISHED)
                FakeResponse(200, {"id": "ig-media-rec"}),
                # 4. permalink
                FakeResponse(200, {"permalink": "https://www.instagram.com/reel/RECOVERED/"}),
            ]
            session.post.return_value = FakeResponse(400, rupload_err, text=json.dumps(rupload_err))

            pub = MetaPublisher(
                ig_user_id="17841400000000",
                ig_access_token="ig-tok",
                poll_interval=1,
                max_wait_seconds=300,
                session=session,
            )
            with patch(
                "src.meta_publisher.normalize_video_for_instagram",
                side_effect=fake_norm,
            ), patch.object(
                pub, "_wait_for_ig_container", return_value=None
            ) as wait_mock:
                res = pub.publish_instagram_reel(video_path, "Recuperación IN_PROGRESS")

            self.assertTrue(res.success)
            self.assertEqual(res.media_id, "ig-media-rec")
            self.assertEqual(res.url, "https://www.instagram.com/reel/RECOVERED/")
            wait_mock.assert_called_once_with("ig-cont-rec", "ig-tok", max_wait_seconds=180)
            # Solo llamó a rupload (nunca a tmpfiles.org)
            self.assertEqual(session.post.call_count, 1)
            self.assertIn("rupload.facebook.com", session.post.call_args.args[0])
            self.assertFalse(created_paths[0].exists())

    def test_publish_instagram_reel_fallback_to_video_url_when_rupload_fails_and_container_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            video_path = Path(tmp) / "EP2 - CLARA - 18 DIC.mp4"
            video_path.write_bytes(b"0123456789")
            fake_norm, created_paths = self._make_fake_normalizer(b"0123456789")

            rupload_err = {
                "debug_info": {
                    "retriable": False,
                    "type": "ProcessingFailedError",
                    "message": "Request processing failed",
                }
            }
            tmpfiles_resp = {
                "status": "success",
                "data": {"url": "http://tmpfiles.org/555666/reel.mp4"},
            }
            session = MagicMock()
            session.request.side_effect = [
                # 1. Crear contenedor resumable
                FakeResponse(
                    200,
                    {
                        "id": "ig-cont-1",
                        "uri": "https://rupload.facebook.com/ig-api-upload/v22.0/ig-cont-1",
                    },
                ),
                # 2. Diagnóstico tras HTTP 400 -> ERROR
                FakeResponse(200, {"status_code": "ERROR", "status": "Error: Failed"}),
                # 3. Crear nuevo contenedor con video_url
                FakeResponse(200, {"id": "ig-cont-url-2"}),
                # 4. Poll -> FINISHED
                FakeResponse(200, {"status_code": "FINISHED"}),
                # 5. media_publish
                FakeResponse(200, {"id": "ig-media-url-99"}),
                # 6. permalink
                FakeResponse(200, {"permalink": "https://www.instagram.com/reel/VIA_URL/"}),
            ]
            session.post.side_effect = [
                FakeResponse(400, rupload_err, text=json.dumps(rupload_err)),
                FakeResponse(200, tmpfiles_resp, text=json.dumps(tmpfiles_resp)),
            ]

            pub = MetaPublisher(
                ig_user_id="17841400000000",
                ig_access_token="ig-tok",
                poll_interval=1,
                session=session,
            )
            with patch(
                "src.meta_publisher.normalize_video_for_instagram",
                side_effect=fake_norm,
            ):
                res = pub.publish_instagram_reel(video_path, "Fallback video_url")

            self.assertTrue(res.success)
            self.assertEqual(res.media_id, "ig-media-url-99")
            self.assertEqual(res.url, "https://www.instagram.com/reel/VIA_URL/")
            self.assertIn("video_url", res.note or "")
            self.assertFalse(created_paths[0].exists())

            # Verificar subida a tmpfiles.org
            self.assertEqual(session.post.call_count, 2)
            self.assertEqual(
                session.post.call_args_list[1].args[0],
                "https://tmpfiles.org/api/v1/upload",
            )

            # Verificar nuevo contenedor con video_url HTTPS /dl/ y sin upload_type
            fallback_create_call = session.request.call_args_list[2]
            self.assertEqual(
                fallback_create_call.kwargs["data"]["video_url"],
                "https://tmpfiles.org/dl/555666/reel.mp4",
            )
            self.assertNotIn("upload_type", fallback_create_call.kwargs["data"])
            self.assertEqual(fallback_create_call.kwargs["data"]["media_type"], "REELS")

            publish_call = session.request.call_args_list[4]
            self.assertEqual(publish_call.kwargs["data"]["creation_id"], "ig-cont-url-2")

    def test_publish_instagram_reel_fallback_to_video_url_when_in_progress_later_turns_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            video_path = Path(tmp) / "EP2 - CLARA - 18 DIC.mp4"
            video_path.write_bytes(b"0123456789")
            fake_norm, created_paths = self._make_fake_normalizer(b"0123456789")

            rupload_err = {
                "debug_info": {
                    "retriable": False,
                    "type": "ProcessingFailedError",
                    "message": "Request processing failed",
                }
            }
            tmpfiles_resp = {
                "status": "success",
                "data": {"url": "https://tmpfiles.org/777888/reel.mp4"},
            }
            session = MagicMock()
            session.request.side_effect = [
                # 1. Crear contenedor resumable
                FakeResponse(
                    200,
                    {
                        "id": "ig-cont-1",
                        "uri": "https://rupload.facebook.com/ig-api-upload/v22.0/ig-cont-1",
                    },
                ),
                # 2. Diagnóstico tras HTTP 400 -> IN_PROGRESS
                FakeResponse(200, {"status_code": "IN_PROGRESS"}),
                # 3. Poll durante recuperación -> ERROR
                FakeResponse(200, {"status_code": "ERROR", "status": "Error: Timeout"}),
                # 4. Crear contenedor fallback con video_url
                FakeResponse(200, {"id": "ig-cont-url-3"}),
                # 5. Poll fallback -> FINISHED
                FakeResponse(200, {"status_code": "FINISHED"}),
                # 6. media_publish fallback
                FakeResponse(200, {"id": "ig-media-url-100"}),
                # 7. permalink
                FakeResponse(200, {"permalink": "https://www.instagram.com/reel/VIA_URL_2/"}),
            ]
            session.post.side_effect = [
                FakeResponse(400, rupload_err, text=json.dumps(rupload_err)),
                FakeResponse(200, tmpfiles_resp, text=json.dumps(tmpfiles_resp)),
            ]

            pub = MetaPublisher(
                ig_user_id="17841400000000",
                ig_access_token="ig-tok",
                poll_interval=1,
                session=session,
            )
            with patch(
                "src.meta_publisher.normalize_video_for_instagram",
                side_effect=fake_norm,
            ), patch("src.meta_publisher.time.sleep", return_value=None):
                res = pub.publish_instagram_reel(video_path, "Fallback tras IN_PROGRESS -> ERROR")

            self.assertTrue(res.success)
            self.assertEqual(res.media_id, "ig-media-url-100")
            self.assertEqual(res.url, "https://www.instagram.com/reel/VIA_URL_2/")
            self.assertIn("video_url", res.note or "")
            self.assertFalse(created_paths[0].exists())
            fallback_create_call = session.request.call_args_list[3]
            self.assertEqual(
                fallback_create_call.kwargs["data"]["video_url"],
                "https://tmpfiles.org/dl/777888/reel.mp4",
            )

    def test_publish_instagram_reel_keep_normalized_preserves_temp_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            video_path = Path(tmp) / "EP2 - CLARA - 18 DIC.mp4"
            video_path.write_bytes(b"0123456789")
            fake_norm, created_paths = self._make_fake_normalizer(b"norm-data")

            session = MagicMock()
            session.request.side_effect = [
                FakeResponse(
                    200,
                    {
                        "id": "ig-cont-keep",
                        "uri": "https://rupload.facebook.com/ig-api-upload/v22.0/ig-cont-keep",
                    },
                ),
                FakeResponse(200, {"status_code": "FINISHED"}),
                FakeResponse(200, {"id": "ig-media-keep"}),
                FakeResponse(200, {"permalink": "https://www.instagram.com/reel/KEEP/"}),
            ]
            session.post.return_value = FakeResponse(200, {"success": True})

            pub = MetaPublisher(
                ig_user_id="17841400000000",
                ig_access_token="ig-tok",
                poll_interval=1,
                session=session,
            )
            with patch(
                "src.meta_publisher.normalize_video_for_instagram",
                side_effect=fake_norm,
            ):
                res = pub.publish_instagram_reel(video_path, "Caption", keep_normalized=True)

            self.assertTrue(res.success)
            self.assertEqual(res.normalized_video_path, created_paths[0])
            self.assertTrue(created_paths[0].exists())

    def test_publish_facebook_reel_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            video_path = Path(tmp) / "RELOJ - 8 DIC.mp4"
            video_path.write_bytes(b"abcdefghij")

            session = MagicMock()
            session.request.side_effect = [
                FakeResponse(
                    200,
                    {
                        "video_id": "fb-vid-55",
                        "upload_url": "https://rupload.facebook.com/video-upload/fb-vid-55",
                    },
                ),
                FakeResponse(200, {"success": True}),
                FakeResponse(200, {"permalink_url": "/reel/fb-vid-55/"}),
            ]
            session.post.return_value = FakeResponse(200, {"success": True})

            pub = MetaPublisher(
                ig_user_id="178",
                fb_page_id="999999",
                ig_access_token="ig-tok",
                fb_page_access_token="fb-tok",
                session=session,
            )
            res = pub.publish_facebook_reel(video_path, "Desc FB #sauce")
            self.assertTrue(res.success)
            self.assertEqual(res.url, "https://www.facebook.com/reel/fb-vid-55/")

            fb_rupload_call = session.post.call_args
            self.assertEqual(
                fb_rupload_call.kwargs["headers"],
                {
                    "Authorization": "OAuth fb-tok",
                    "offset": "0",
                    "file_size": "10",
                    "Content-Type": "application/octet-stream",
                },
            )

            finish_call = session.request.call_args_list[1]
            self.assertEqual(finish_call.kwargs["data"]["upload_phase"], "finish")
            self.assertEqual(finish_call.kwargs["data"]["video_state"], "PUBLISHED")


class TestTikTokPublisher(unittest.TestCase):
    def test_calculate_tiktok_chunks_floor_rule(self):
        # < 64 MB -> 1 solo chunk del tamaño exacto
        self.assertEqual(calculate_tiktok_chunks(3_000_000), (3_000_000, 1))
        self.assertEqual(calculate_tiktok_chunks(64 * 1024 * 1024), (64 * 1024 * 1024, 1))

        # 65 MB -> chunk de 10 MB, 65 // 10 = 6 chunks (último absorbe 15 MB)
        size_65mb = 65 * 1024 * 1024
        chunk_size, total_chunks = calculate_tiktok_chunks(size_65mb)
        self.assertEqual(chunk_size, 10 * 1024 * 1024)
        self.assertEqual(total_chunks, 6)

    def test_publish_tiktok_self_only_and_refresh_on_401(self):
        with tempfile.TemporaryDirectory() as tmp:
            video_path = Path(tmp) / "RELOJ - 8 DIC.mp4"
            video_path.write_bytes(b"123456789012345")  # 15 bytes

            session = MagicMock()
            session.post.side_effect = [
                # 1. init falla con 401 -> dispara refresh
                FakeResponse(
                    401,
                    {"error": {"code": "access_token_invalid", "message": "expired"}},
                ),
                # 2. refresh token ok con rotación
                FakeResponse(
                    200,
                    {"access_token": "new-tt-token", "refresh_token": "new-rft"},
                ),
                # 3. init reintentado ok
                FakeResponse(
                    200,
                    {
                        "error": {"code": "ok"},
                        "data": {
                            "publish_id": "pub_123",
                            "upload_url": "https://open-upload.tiktokapis.com/video/?id=1",
                        },
                    },
                ),
                # 4. status fetch
                FakeResponse(
                    200,
                    {
                        "error": {"code": "ok"},
                        "data": {"status": "PUBLISH_COMPLETE"},
                    },
                ),
            ]
            session.put.return_value = FakeResponse(201, text="")

            pub = TikTokPublisher(
                access_token="old-tt-token",
                privacy_level="SELF_ONLY",
                client_key="ck",
                client_secret="cs",
                refresh_token="old-rft",
                poll_interval=1,
                session=session,
            )
            res = pub.publish_video(video_path, "RELOJ #sauce")

            self.assertTrue(res.success)
            self.assertEqual(res.media_id, "pub_123")
            self.assertIn("SELF_ONLY", res.note or "")
            self.assertIn("rotó", res.note or "")

            put_headers = session.put.call_args.kwargs["headers"]
            self.assertEqual(put_headers["Content-Range"], "bytes 0-14/15")
            self.assertEqual(put_headers["Content-Type"], "video/mp4")

    def test_upload_tiktok_draft_inbox(self):
        with tempfile.TemporaryDirectory() as tmp:
            video_path = Path(tmp) / "draft.mp4"
            video_path.write_bytes(b"abcdefghij")

            session = MagicMock()
            session.post.side_effect = [
                FakeResponse(
                    200,
                    {
                        "error": {"code": "ok"},
                        "data": {
                            "publish_id": "v_pub_inbox~v2.999",
                            "upload_url": "https://open-upload.tiktokapis.com/video/?id=inbox",
                        },
                    },
                ),
                FakeResponse(
                    200,
                    {
                        "error": {"code": "ok"},
                        "data": {"status": "SEND_TO_USER_INBOX"},
                    },
                ),
            ]
            session.put.return_value = FakeResponse(201, text="")

            pub = TikTokPublisher(access_token="tt-tok", poll_interval=1, session=session)
            res = pub.upload_video_draft(video_path)

            self.assertTrue(res.success)
            self.assertEqual(res.media_id, "v_pub_inbox~v2.999")
            self.assertEqual(res.url, "tiktok_inbox:v_pub_inbox~v2.999")
            self.assertIn("video.upload", res.note or "")

            init_call = session.post.call_args_list[0]
            self.assertTrue(init_call.args[0].endswith("/v2/post/publish/inbox/video/init/"))
            self.assertNotIn("post_info", init_call.kwargs["json"])


class TestNotifierAndIntegration(unittest.TestCase):
    def test_telegram_notifier_formats_html_safely(self):
        session = MagicMock()
        session.post.return_value = FakeResponse(200, {"ok": True})
        notifier = TelegramNotifier("bot-tok", "12345", session=session)

        msg = notifier.format_execution_summary(
            target_date=date(2026, 12, 8),
            month_folder="DICIEMBRE",
            video_reports=[
                VideoExecutionReport(
                    title="RELOJ <Prueba>",
                    filename="RELOJ - 8 DIC.mp4",
                    results=[
                        PublishResult("Instagram", True, url="https://instagram.com/reel/1"),
                        PublishResult("Facebook", False, error="Fallo <API>"),
                        PublishResult("TikTok", True, skipped=True, note="Estado: Publicado"),
                    ],
                    moved_to_folder="PUBLICADOS",
                )
            ],
        )
        self.assertIn("RELOJ &lt;Prueba&gt;", msg)
        self.assertIn("Fallo &lt;API&gt;", msg)
        self.assertIn("📦 <b>Drive:</b> Movido a <code>PUBLICADOS</code>", msg)
        self.assertTrue(notifier.send_message(msg))

    def test_run_autopublish_idempotent_retry_on_partial_failure(self):
        """Si FB falla en el primer intento, IG y TikTok quedan Publicado y el 2do intento solo corre FB."""
        with tempfile.TemporaryDirectory() as tmp:
            fake_sheet_rows = [
                [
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
                ],
                [
                    "2026-12-08",
                    "RELOJ",
                    "RELOJ - 8 DIC.mp4",
                    "El tiempo pasa",
                    "#elrefugiodelsauce",
                    "Reflexión",
                    "Pregunta",
                    "Pendiente",
                    "Pendiente",
                    "Pendiente",
                    "",
                    "",
                ],
            ]

            class FakeDriveSheetsManager:
                def __init__(self, *args, **kwargs):
                    from src.drive_sheets import ControlSheetContext, SheetRow

                    self.sauce_sheet_id = "sheet-1"
                    self.sauce_videos_folder_id = "videos-folder-1"
                    self.moved_files = []
                    self.ctx = ControlSheetContext("sheet-1", "Hoja 1", list(SHEET_HEADERS))
                    self.row = SheetRow(
                        row_number=2,
                        values=dict(zip(fake_sheet_rows[0], fake_sheet_rows[1])),
                    )

                def get_sauce_folder_id(self):
                    return "sauce-id"

                def get_videos_folder_id(self, sauce_folder_id=None):
                    return self.sauce_videos_folder_id

                def get_folder_display_name(self, folder_id):
                    return "Sauce"

                def get_or_create_control_sheet(self, sauce_folder_id=None):
                    return self.ctx

                def read_sheet_rows(self, ctx):
                    return [self.row]

                def find_videos_for_date(self, target_date, sauce_folder_id=None):
                    return [
                        DriveVideoFile(
                            file_id="drive-vid-1",
                            name="RELOJ - 8 DIC.mp4",
                            title="RELOJ",
                            day=8,
                            month_short="DIC",
                        )
                    ]

                def find_matching_row(self, rows, video, target_date, total_videos_today=1):
                    return self.row

                def download_video(self, file_id, destination_path):
                    p = Path(destination_path)
                    p.write_bytes(b"mp4-content")
                    return p

                def update_row_fields(self, ctx, row, updates):
                    row.values.update(updates)

                def move_video_to_published_folder(self, file_id, videos_folder_id=None, sauce_folder_id=None):
                    self.moved_files.append(file_id)
                    return "PUBLICADOS"

            fake_mgr = FakeDriveSheetsManager()

            meta_mock = MagicMock()
            meta_mock.publish_instagram_reel.return_value = PublishResult(
                "Instagram", True, url="https://instagram.com/reel/ok"
            )
            meta_mock.publish_facebook_reel.side_effect = [
                PublishResult("Facebook", False, error="Timeout FB"),
                PublishResult("Facebook", True, url="https://facebook.com/reel/ok"),
            ]

            tiktok_mock = MagicMock()
            tiktok_mock.publish_video.return_value = PublishResult(
                "TikTok", True, url="tiktok_publish_id:tt1 (SELF_ONLY)", note="SELF_ONLY"
            )

            sent_messages = []

            def fake_send(self, target_date, video_reports, **kwargs):
                sent_messages.append((video_reports, kwargs))
                return True

            env_vars = {
                "LYRA_ROOT_FOLDER_ID": "lyra-id",
                "GOOGLE_CREDENTIALS_JSON": "{}",
                "TARGET_DATE": "2026-12-08",
                "TELEGRAM_BOT_TOKEN": "tg-tok",
                "TELEGRAM_CHAT_ID": "tg-chat",
                "DRY_RUN": "false",
            }

            with patch.dict(os.environ, env_vars, clear=False), patch(
                "main.ENABLE_TIKTOK", True
            ), patch(
                "main.DriveSheetsManager", return_value=fake_mgr
            ), patch(
                "main._build_publishers", return_value=(meta_mock, tiktok_mock)
            ), patch.object(
                TelegramNotifier, "send_execution_summary", autospec=True, side_effect=fake_send
            ):
                # Ejecución 1: IG OK, FB falla, TikTok OK -> retorna 1 y NO mueve a PUBLICADOS
                rc1 = main.run_autopublish()
                self.assertEqual(rc1, 1)
                self.assertEqual(fake_mgr.row.values["Estado_IG"], "Publicado")
                self.assertEqual(fake_mgr.row.values["Estado_FB"], "Pendiente")
                self.assertEqual(fake_mgr.row.values["Estado_TikTok"], "Publicado")
                self.assertIn("Timeout FB", fake_mgr.row.values["Notas_Error"])
                self.assertEqual(fake_mgr.moved_files, [])

                # Ejecución 2: Solo debe reintentar FB, sin duplicar IG ni TikTok -> retorna 0 y mueve a PUBLICADOS
                rc2 = main.run_autopublish()
                self.assertEqual(rc2, 0)
                self.assertEqual(fake_mgr.row.values["Estado_FB"], "Publicado")
                self.assertEqual(fake_mgr.moved_files, ["drive-vid-1"])
                self.assertEqual(sent_messages[1][0][0].moved_to_folder, "PUBLICADOS")
                self.assertEqual(meta_mock.publish_instagram_reel.call_count, 1)
                self.assertEqual(meta_mock.publish_facebook_reel.call_count, 2)
                self.assertEqual(tiktok_mock.publish_video.call_count, 1)
                self.assertEqual(len(sent_messages), 2)

    def test_run_autopublish_skips_meta_without_error_when_tokens_missing(self):
        """Si faltan credenciales de Meta, IG y FB se omiten sin error y TikTok sí publica."""
        from src.drive_sheets import ControlSheetContext, SheetRow

        class FakeDriveSheetsManager:
            def __init__(self, *args, **kwargs):
                self.sauce_sheet_id = "sheet-1"
                self.sauce_videos_folder_id = "videos-folder-1"
                self.ctx = ControlSheetContext("sheet-1", "Hoja 1", list(SHEET_HEADERS))
                self.download_count = 0
                self.row = SheetRow(
                    row_number=2,
                    values={
                        "Fecha_Programada": "2026-12-08",
                        "Titulo": "RELOJ",
                        "Archivo_MP4": "RELOJ - 8 DIC.mp4",
                        "Copy_Descripcion": "El tiempo pasa",
                        "Hashtags": "#elrefugiodelsauce",
                        "Tema_Pilar": "Reflexión",
                        "Tipo_Gancho": "Pregunta",
                        "Estado_IG": "Pendiente",
                        "Estado_FB": "Pendiente",
                        "Estado_TikTok": "Pendiente",
                        "URL_Publicacion": "",
                        "Notas_Error": "",
                    },
                )

            def get_sauce_folder_id(self):
                return "sauce-id"

            def get_videos_folder_id(self, sauce_folder_id=None):
                return self.sauce_videos_folder_id

            def get_folder_display_name(self, folder_id):
                return "Sauce"

            def get_or_create_control_sheet(self, sauce_folder_id=None):
                return self.ctx

            def read_sheet_rows(self, ctx):
                return [self.row]

            def find_videos_for_date(self, target_date, sauce_folder_id=None):
                return [
                    DriveVideoFile(
                        file_id="drive-vid-1",
                        name="RELOJ - 8 DIC.mp4",
                        title="RELOJ",
                        day=8,
                        month_short="DIC",
                    )
                ]

            def find_matching_row(self, rows, video, target_date, total_videos_today=1):
                return self.row

            def download_video(self, file_id, destination_path):
                self.download_count += 1
                p = Path(destination_path)
                p.write_bytes(b"mp4-content")
                return p

            def update_row_fields(self, ctx, row, updates):
                row.values.update(updates)

        fake_mgr = FakeDriveSheetsManager()
        sent_messages = []

        def fake_send(self, target_date, video_reports, **kwargs):
            sent_messages.append((video_reports, kwargs))
            return True

        env_vars = {
            "LYRA_ROOT_FOLDER_ID": "lyra-id",
            "GOOGLE_CREDENTIALS_JSON": "{}",
            "TARGET_DATE": "2026-12-08",
            "TELEGRAM_BOT_TOKEN": "tg-tok",
            "TELEGRAM_CHAT_ID": "tg-chat",
            "META_ACCESS_TOKEN": "",
            "IG_USER_ID": "",
            "FB_PAGE_ID": "",
            "IG_ACCESS_TOKEN": "",
            "FB_PAGE_ACCESS_TOKEN": "",
            "TIKTOK_ACCESS_TOKEN": "tt-tok",
            "DRY_RUN": "false",
        }

        with patch.dict(os.environ, env_vars, clear=False), patch(
            "main.ENABLE_TIKTOK", True
        ), patch(
            "main.DriveSheetsManager", return_value=fake_mgr
        ), patch.object(
            MetaPublisher, "publish_instagram_reel"
        ) as ig_mock, patch.object(
            MetaPublisher, "publish_facebook_reel"
        ) as fb_mock, patch.object(
            TikTokPublisher,
            "publish_video",
            return_value=PublishResult(
                "TikTok", True, url="tiktok_publish_id:tt1 (SELF_ONLY)", note="SELF_ONLY"
            ),
        ) as tt_mock, patch.object(
            TelegramNotifier, "send_execution_summary", autospec=True, side_effect=fake_send
        ):
            # Ejecución 1: IG y FB se omiten sin error; TikTok se publica
            rc1 = main.run_autopublish()
            self.assertEqual(rc1, 0)
            ig_mock.assert_not_called()
            fb_mock.assert_not_called()
            self.assertEqual(tt_mock.call_count, 1)
            self.assertEqual(fake_mgr.download_count, 1)
            self.assertEqual(fake_mgr.row.values["Estado_IG"], "Pendiente")
            self.assertEqual(fake_mgr.row.values["Estado_FB"], "Pendiente")
            self.assertEqual(fake_mgr.row.values["Estado_TikTok"], "Publicado")
            self.assertEqual(fake_mgr.row.values["Notas_Error"], "")

            results_by_platform = {r.platform: r for r in sent_messages[0][0][0].results}
            self.assertTrue(results_by_platform["Instagram"].success)
            self.assertTrue(results_by_platform["Instagram"].skipped)
            self.assertIn("Meta", results_by_platform["Instagram"].note or "")
            self.assertTrue(results_by_platform["Facebook"].success)
            self.assertTrue(results_by_platform["Facebook"].skipped)
            self.assertIn("Meta", results_by_platform["Facebook"].note or "")

            # Ejecución 2: Solo quedan IG y FB sin credenciales -> ni siquiera descarga el video
            rc2 = main.run_autopublish()
            self.assertEqual(rc2, 0)
            self.assertEqual(fake_mgr.download_count, 1)
            ig_mock.assert_not_called()
            fb_mock.assert_not_called()
            self.assertEqual(tt_mock.call_count, 1)
            self.assertEqual(fake_mgr.row.values["Notas_Error"], "")

    def test_run_autopublish_publishes_diciembre_and_arbitrary_mp4_for_target_date(self):
        """Publica un .mp4 dentro de DICIEMBRE y un .mp4 arbitrario suelto si coinciden en Control_Sauce."""
        from src.drive_sheets import ControlSheetContext, FOLDER_MIME_TYPE, SheetRow

        target_str = "2026-12-11"
        row_trafico = SheetRow(
            row_number=2,
            values={
                "Fecha_Programada": target_str,
                "Titulo": "RELOJ",
                "Archivo_MP4": "TRÁFICO - RELOJ - 11 DIC.mp4",
                "Copy_Descripcion": "Copy tráfico",
                "Hashtags": "#sauce",
                "Tema_Pilar": "Reflexión",
                "Tipo_Gancho": "Gancho",
                "Estado_IG": "Pendiente",
                "Estado_FB": "Pendiente",
                "Estado_TikTok": "Pendiente",
                "URL_Publicacion": "",
                "Notas_Error": "",
            },
        )
        row_arb = SheetRow(
            row_number=3,
            values={
                "Fecha_Programada": target_str,
                "Titulo": "CLIP LIBRE",
                "Archivo_MP4": "clip_arbitrario.mp4",
                "Copy_Descripcion": "Copy libre",
                "Hashtags": "#sauce",
                "Tema_Pilar": "Reflexión",
                "Tipo_Gancho": "Gancho",
                "Estado_IG": "Pendiente",
                "Estado_FB": "Pendiente",
                "Estado_TikTok": "Pendiente",
                "URL_Publicacion": "",
                "Notas_Error": "",
            },
        )

        drive = MagicMock()
        drive.files().get().execute.return_value = {"name": "Videos"}
        drive.files().list().execute.side_effect = [
            {
                "files": [
                    {
                        "id": "folder-dic",
                        "name": "DICIEMBRE",
                        "mimeType": FOLDER_MIME_TYPE,
                    },
                    {
                        "id": "v-arb",
                        "name": "clip_arbitrario.mp4",
                        "mimeType": "video/mp4",
                        "size": "123",
                    },
                ]
            },
            {
                "files": [
                    {
                        "id": "v-trafico",
                        "name": "TRÁFICO - RELOJ - 11 DIC.mp4",
                        "mimeType": "video/mp4",
                        "size": "456",
                    }
                ]
            },
        ]

        mgr = DriveSheetsManager(
            lyra_root_folder_id="lyra-id",
            credentials_json="{}",
            sauce_sheet_id="sheet-1",
            sauce_videos_folder_id="videos-root",
            drive_service=drive,
            sheets_service=MagicMock(),
        )
        ctx = ControlSheetContext("sheet-1", "Control_Sauce", list(SHEET_HEADERS))
        sent_messages = []

        def fake_send(self, target_date, video_reports, **kwargs):
            sent_messages.append((video_reports, kwargs))
            return True

        env_vars = {
            "LYRA_ROOT_FOLDER_ID": "lyra-id",
            "GOOGLE_CREDENTIALS_JSON": "{}",
            "SAUCE_SHEET_ID": "sheet-1",
            "SAUCE_VIDEOS_FOLDER_ID": "videos-root",
            "TARGET_DATE": target_str,
            "TELEGRAM_BOT_TOKEN": "tg-tok",
            "TELEGRAM_CHAT_ID": "tg-chat",
            "META_ACCESS_TOKEN": "",
            "IG_USER_ID": "",
            "FB_PAGE_ID": "",
            "IG_ACCESS_TOKEN": "",
            "FB_PAGE_ACCESS_TOKEN": "",
            "TIKTOK_ACCESS_TOKEN": "tt-tok",
            "DRY_RUN": "false",
        }

        with patch.dict(os.environ, env_vars, clear=False), patch(
            "main.ENABLE_TIKTOK", True
        ), patch(
            "main.DriveSheetsManager", return_value=mgr
        ), patch.object(
            mgr, "get_or_create_control_sheet", return_value=ctx
        ), patch.object(
            mgr, "read_sheet_rows", return_value=[row_trafico, row_arb]
        ), patch.object(
            mgr,
            "download_video",
            side_effect=lambda fid, dest: Path(dest).write_bytes(b"mp4-bytes") or Path(dest),
        ), patch.object(
            mgr,
            "update_row_fields",
            side_effect=lambda _ctx, r, updates: r.values.update(updates),
        ), patch.object(
            TikTokPublisher,
            "publish_video",
            return_value=PublishResult(
                "TikTok", True, url="tiktok_publish_id:tt1 (SELF_ONLY)", note="SELF_ONLY"
            ),
        ) as tt_mock, patch.object(
            TelegramNotifier, "send_execution_summary", autospec=True, side_effect=fake_send
        ):
            rc = main.run_autopublish()
            self.assertEqual(rc, 0)
            self.assertEqual(tt_mock.call_count, 2)
            self.assertEqual(row_trafico.values["Estado_TikTok"], "Publicado")
            self.assertEqual(row_arb.values["Estado_TikTok"], "Publicado")
            self.assertEqual(row_trafico.values["Notas_Error"], "")
            self.assertEqual(row_arb.values["Notas_Error"], "")
            self.assertEqual(len(sent_messages), 1)
            self.assertEqual(len(sent_messages[0][0]), 2)

    def test_run_autopublish_moves_with_inactive_networks_respects_dry_run_and_handles_move_error(self):
        """Mueve el .mp4 cuando las redes activas quedan Publicado (omitiendo inactivas), respeta DRY_RUN y tolera error al mover."""
        from src.drive_sheets import ControlSheetContext, SheetRow

        def _make_fake_mgr(move_side_effect=None):
            class FakeMgr:
                def __init__(self):
                    self.sauce_sheet_id = "sheet-1"
                    self.sauce_videos_folder_id = "videos-1"
                    self.ctx = ControlSheetContext("sheet-1", "Control_Sauce", list(SHEET_HEADERS))
                    self.moved_calls = []
                    self.row = SheetRow(
                        row_number=2,
                        values={
                            "Fecha_Programada": "2026-12-08",
                            "Titulo": "RELOJ",
                            "Archivo_MP4": "RELOJ - 8 DIC.mp4",
                            "Copy_Descripcion": "Copy",
                            "Hashtags": "#sauce",
                            "Tema_Pilar": "Reflexión",
                            "Tipo_Gancho": "Gancho",
                            "Estado_IG": "Publicado",
                            "Estado_FB": "Pendiente",
                            "Estado_TikTok": "Omitido",
                            "URL_Publicacion": "",
                            "Notas_Error": "",
                        },
                    )

                def get_sauce_folder_id(self):
                    return "sauce-id"

                def get_videos_folder_id(self, sauce_folder_id=None):
                    return self.sauce_videos_folder_id

                def get_folder_display_name(self, folder_id):
                    return "Sauce"

                def get_or_create_control_sheet(self, sauce_folder_id=None):
                    return self.ctx

                def read_sheet_rows(self, ctx):
                    return [self.row]

                def find_videos_for_date(self, target_date, sauce_folder_id=None):
                    return [
                        DriveVideoFile(
                            file_id="drive-vid-99",
                            name="RELOJ - 8 DIC.mp4",
                            title="RELOJ",
                            day=8,
                            month_short="DIC",
                        )
                    ]

                def find_matching_row(self, rows, video, target_date, total_videos_today=1):
                    return self.row

                def download_video(self, file_id, destination_path):
                    p = Path(destination_path)
                    p.write_bytes(b"mp4-content")
                    return p

                def update_row_fields(self, ctx, row, updates):
                    row.values.update(updates)

                def move_video_to_published_folder(self, file_id, videos_folder_id=None, sauce_folder_id=None):
                    self.moved_calls.append(file_id)
                    if move_side_effect:
                        raise move_side_effect
                    return "PUBLICADOS"

            return FakeMgr()

        base_env = {
            "LYRA_ROOT_FOLDER_ID": "lyra-id",
            "GOOGLE_CREDENTIALS_JSON": "{}",
            "TARGET_DATE": "2026-12-08",
            "TELEGRAM_BOT_TOKEN": "tg-tok",
            "TELEGRAM_CHAT_ID": "tg-chat",
        }

        # Caso 1: DRY_RUN=true con todas las redes activas ya en Publicado -> no mueve en Drive
        mgr_dry = _make_fake_mgr()
        mgr_dry.row.values["Estado_FB"] = "Publicado"
        with patch.dict(os.environ, {**base_env, "DRY_RUN": "true"}, clear=False), patch(
            "main.DriveSheetsManager", return_value=mgr_dry
        ), patch(
            "main._build_publishers", return_value=(MagicMock(), MagicMock())
        ), patch.object(
            TelegramNotifier, "send_execution_summary", autospec=True, return_value=True
        ):
            self.assertEqual(main.run_autopublish(), 0)
            self.assertEqual(mgr_dry.moved_calls, [])

        # Caso 2: IG=Publicado, FB=Pendiente, TikTok=Omitido -> publica FB y mueve automáticamente
        mgr_active = _make_fake_mgr()
        meta_mock = MagicMock()
        meta_mock.publish_facebook_reel.return_value = PublishResult(
            "Facebook", True, url="https://facebook.com/reel/ok"
        )
        sent_reports = []
        with patch.dict(os.environ, {**base_env, "DRY_RUN": "false"}, clear=False), patch(
            "main.DriveSheetsManager", return_value=mgr_active
        ), patch(
            "main._build_publishers", return_value=(meta_mock, MagicMock())
        ), patch.object(
            TelegramNotifier,
            "send_execution_summary",
            autospec=True,
            side_effect=lambda _self, target_date=None, video_reports=None, **_kw: sent_reports.append(video_reports) or True,
        ):
            self.assertEqual(main.run_autopublish(), 0)
            self.assertEqual(mgr_active.row.values["Estado_FB"], "Publicado")
            self.assertEqual(mgr_active.moved_calls, ["drive-vid-99"])
            self.assertEqual(sent_reports[0][0].moved_to_folder, "PUBLICADOS")

        # Caso 3: Error al mover (FileNotFoundError) -> conserva Publicado, devuelve 0 y agrega nota
        mgr_err = _make_fake_mgr(move_side_effect=FileNotFoundError("Falta PUBLICADOS"))
        sent_err_reports = []
        with patch.dict(os.environ, {**base_env, "DRY_RUN": "false"}, clear=False), patch(
            "main.DriveSheetsManager", return_value=mgr_err
        ), patch(
            "main._build_publishers", return_value=(meta_mock, MagicMock())
        ), patch.object(
            TelegramNotifier,
            "send_execution_summary",
            autospec=True,
            side_effect=lambda _self, target_date=None, video_reports=None, **_kw: sent_err_reports.append(video_reports) or True,
        ):
            self.assertEqual(main.run_autopublish(), 0)
            self.assertEqual(mgr_err.row.values["Estado_FB"], "Publicado")
            self.assertIsNone(sent_err_reports[0][0].moved_to_folder)
            self.assertTrue(
                any("PUBLICADOS" in note for note in sent_err_reports[0][0].notes)
            )

    def test_run_autopublish_tiktok_disabled_by_default_succeeds_and_archives_with_ig_fb(self):
        """Con ENABLE_TIKTOK=False, omite TikTok, termina en 0 y archiva cuando IG y FB publican."""
        from src.drive_sheets import ControlSheetContext, SheetRow

        self.assertFalse(main.ENABLE_TIKTOK)

        class FakeMgr:
            def __init__(self):
                self.sauce_sheet_id = "sheet-1"
                self.sauce_videos_folder_id = "videos-1"
                self.ctx = ControlSheetContext("sheet-1", "Control_Sauce", list(SHEET_HEADERS))
                self.moved_calls = []
                self.row = SheetRow(
                    row_number=2,
                    values={
                        "Fecha_Programada": "2026-12-18",
                        "Titulo": "CLARA",
                        "Archivo_MP4": "EP2 - CLARA - 18 DIC.mp4",
                        "Copy_Descripcion": "Copy",
                        "Hashtags": "#sauce",
                        "Tema_Pilar": "Reflexión",
                        "Tipo_Gancho": "Gancho",
                        "Estado_IG": "Pendiente",
                        "Estado_FB": "Pendiente",
                        "Estado_TikTok": "Pendiente",
                        "URL_Publicacion": "",
                        "Notas_Error": "",
                    },
                )

            def get_sauce_folder_id(self):
                return "sauce-id"

            def get_videos_folder_id(self, sauce_folder_id=None):
                return self.sauce_videos_folder_id

            def get_folder_display_name(self, folder_id):
                return "Sauce"

            def get_or_create_control_sheet(self, sauce_folder_id=None):
                return self.ctx

            def read_sheet_rows(self, ctx):
                return [self.row]

            def find_videos_for_date(self, target_date, sauce_folder_id=None):
                return [
                    DriveVideoFile(
                        file_id="drive-vid-ep2",
                        name="EP2 - CLARA - 18 DIC.mp4",
                        title="CLARA",
                        day=18,
                        month_short="DIC",
                    )
                ]

            def find_matching_row(self, rows, video, target_date, total_videos_today=1):
                return self.row

            def download_video(self, file_id, destination_path):
                p = Path(destination_path)
                p.write_bytes(b"mp4-content")
                return p

            def update_row_fields(self, ctx, row, updates):
                row.values.update(updates)

            def move_video_to_published_folder(self, file_id, videos_folder_id=None, sauce_folder_id=None):
                self.moved_calls.append(file_id)
                return "PUBLICADOS"

        fake_mgr = FakeMgr()
        created_normalized: list[Path] = []

        def _fake_ig_publish(local_path, caption, *, keep_normalized=False):
            norm_path = Path(local_path).parent / "EP2 - CLARA - 18 DIC_output_ig.mp4"
            norm_path.write_bytes(b"normalized-mp4")
            created_normalized.append(norm_path)
            return PublishResult(
                "Instagram",
                True,
                url="https://instagram.com/reel/clara",
                normalized_video_path=norm_path if keep_normalized else None,
            )

        meta_mock = MagicMock()
        meta_mock.ig_user_id = "178"
        meta_mock.ig_access_token = "ig-tok"
        meta_mock.fb_page_id = "999"
        meta_mock.fb_page_access_token = "fb-tok"
        meta_mock.publish_instagram_reel.side_effect = _fake_ig_publish
        meta_mock.publish_facebook_reel.return_value = PublishResult(
            "Facebook", True, url="https://facebook.com/reel/clara"
        )
        tiktok_mock = MagicMock()

        env_vars = {
            "LYRA_ROOT_FOLDER_ID": "lyra-id",
            "GOOGLE_CREDENTIALS_JSON": "{}",
            "TARGET_DATE": "2026-12-18",
            "TELEGRAM_BOT_TOKEN": "tg-tok",
            "TELEGRAM_CHAT_ID": "tg-chat",
            "DRY_RUN": "false",
        }
        sent_reports = []
        call_order: list[str] = []
        captured_tiktok_pkg: list[dict] = []

        def _fake_summary(_self, target_date=None, video_reports=None, **_kw):
            call_order.append("summary")
            sent_reports.append(video_reports)
            return True

        def _fake_tiktok_pkg(_self, *, caption, video_path=None, drive_url=None, scheduled_date=None):
            call_order.append("tiktok_package")
            captured_tiktok_pkg.append(
                {
                    "caption": caption,
                    "video_path": video_path,
                    "video_exists_at_send": bool(video_path and video_path.exists()),
                    "drive_url": drive_url,
                    "scheduled_date": scheduled_date,
                }
            )
            return True

        with patch.dict(os.environ, env_vars, clear=False), patch(
            "main.DriveSheetsManager", return_value=fake_mgr
        ), patch(
            "main._build_publishers", return_value=(meta_mock, tiktok_mock)
        ), patch.object(
            TelegramNotifier,
            "send_execution_summary",
            autospec=True,
            side_effect=_fake_summary,
        ), patch.object(
            TelegramNotifier,
            "send_tiktok_manual_package",
            autospec=True,
            side_effect=_fake_tiktok_pkg,
        ):
            rc = main.run_autopublish()

        self.assertEqual(rc, 0)
        self.assertEqual(fake_mgr.row.values["Estado_IG"], "Publicado")
        self.assertEqual(fake_mgr.row.values["Estado_FB"], "Publicado")
        self.assertEqual(fake_mgr.row.values["Estado_TikTok"], "Pendiente")
        tiktok_mock.publish_video.assert_not_called()
        self.assertEqual(fake_mgr.moved_calls, ["drive-vid-ep2"])
        self.assertEqual(sent_reports[0][0].moved_to_folder, "PUBLICADOS")
        results_by_plat = {r.platform: r for r in sent_reports[0][0].results}
        self.assertTrue(results_by_plat["TikTok"].skipped)
        self.assertEqual(results_by_plat["TikTok"].note, "Publicación manual")
        tg_message = TelegramNotifier().format_execution_summary(
            target_date=date(2026, 12, 18),
            video_reports=sent_reports[0],
        )
        self.assertIn("  ✅ <b>TikTok:</b> Publicación manual", tg_message)
        self.assertNotIn("Omitido (Publicación manual)", tg_message)

        # Se pidió conservar el normalizado y se envió después del reporte principal
        self.assertTrue(meta_mock.publish_instagram_reel.call_args.kwargs.get("keep_normalized"))
        self.assertEqual(call_order, ["summary", "tiktok_package"])
        self.assertEqual(len(captured_tiktok_pkg), 1)
        self.assertEqual(captured_tiktok_pkg[0]["caption"], "Copy\n\n#sauce")
        self.assertEqual(captured_tiktok_pkg[0]["video_path"], created_normalized[0])
        self.assertTrue(captured_tiktok_pkg[0]["video_exists_at_send"])
        self.assertEqual(
            captured_tiktok_pkg[0]["drive_url"],
            "https://drive.google.com/file/d/drive-vid-ep2/view",
        )
        self.assertEqual(captured_tiktok_pkg[0]["scheduled_date"], "2026-12-18")
        self.assertFalse(created_normalized[0].exists())

    def test_telegram_send_tiktok_manual_package_under_50mb_sends_plain_copy_and_video(self):
        with tempfile.TemporaryDirectory() as tmp:
            video_path = Path(tmp) / "EP2_output_ig.mp4"
            video_path.write_bytes(b"small-mp4-bytes")

            session = MagicMock()
            session.post.return_value = FakeResponse(200, {"ok": True})
            notifier = TelegramNotifier("bot-tok", "12345", session=session)

            ok = notifier.send_tiktok_manual_package(
                caption="Texto <literal> & real\n\n#sauce #tiktok",
                video_path=video_path,
                drive_url="https://drive.google.com/file/d/abc/view",
                scheduled_date="2026-12-18",
            )
            self.assertTrue(ok)
            self.assertEqual(session.post.call_count, 2)

            msg_call = session.post.call_args_list[0]
            self.assertTrue(msg_call.args[0].endswith("/sendMessage"))
            self.assertEqual(msg_call.kwargs["json"]["text"], "Texto <literal> & real\n\n#sauce #tiktok")
            self.assertNotIn("parse_mode", msg_call.kwargs["json"])
            self.assertNotIn("reply_markup", msg_call.kwargs["json"])

            vid_call = session.post.call_args_list[1]
            self.assertTrue(vid_call.args[0].endswith("/sendVideo"))
            self.assertEqual(vid_call.kwargs["data"]["chat_id"], "12345")
            self.assertEqual(vid_call.kwargs["data"]["supports_streaming"], "true")
            self.assertEqual(
                json.loads(vid_call.kwargs["data"]["reply_markup"]),
                {
                    "inline_keyboard": [
                        [
                            {
                                "text": "✅ Subido a TikTok",
                                "callback_data": "tt_done:2026-12-18",
                            }
                        ]
                    ]
                },
            )
            self.assertEqual(vid_call.kwargs["files"]["video"][0], "EP2_output_ig.mp4")

    def test_telegram_send_tiktok_manual_package_50mb_or_more_sends_drive_link(self):
        with tempfile.TemporaryDirectory() as tmp:
            video_path = Path(tmp) / "big_video.mp4"
            video_path.write_bytes(b"1234567890")

            session = MagicMock()
            session.post.return_value = FakeResponse(200, {"ok": True})
            notifier = TelegramNotifier("bot-tok", "12345", session=session)
            drive_url = "https://drive.google.com/file/d/big123/view"

            with patch("src.notifier.TELEGRAM_MAX_VIDEO_BYTES", 10):
                ok = notifier.send_tiktok_manual_package(
                    caption="Copy TikTok\n\n#sauce",
                    video_path=video_path,
                    drive_url=drive_url,
                    scheduled_date="2026-12-18",
                )

            self.assertTrue(ok)
            self.assertEqual(session.post.call_count, 2)
            self.assertTrue(session.post.call_args_list[0].args[0].endswith("/sendMessage"))
            self.assertEqual(
                session.post.call_args_list[0].kwargs["json"]["text"],
                "Copy TikTok\n\n#sauce",
            )
            self.assertNotIn("reply_markup", session.post.call_args_list[0].kwargs["json"])
            self.assertTrue(session.post.call_args_list[1].args[0].endswith("/sendMessage"))
            self.assertEqual(
                session.post.call_args_list[1].kwargs["json"]["text"],
                drive_url,
            )
            self.assertEqual(
                session.post.call_args_list[1].kwargs["json"]["reply_markup"],
                {
                    "inline_keyboard": [
                        [
                            {
                                "text": "✅ Subido a TikTok",
                                "callback_data": "tt_done:2026-12-18",
                            }
                        ]
                    ]
                },
            )


class TestAuthTikTok(unittest.TestCase):
    def test_pkce_code_challenge_and_authorize_url(self):
        import auth_tiktok

        # Vector RFC 7636 Apéndice B
        verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
        expected_challenge = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
        self.assertEqual(auth_tiktok.compute_code_challenge(verifier), expected_challenge)

        url, state, generated_verifier = auth_tiktok.build_authorize_url(
            "ck_test_123",
            state="st_abc",
            code_verifier=verifier,
        )
        self.assertIn("https://www.tiktok.com/v2/auth/authorize/", url)
        self.assertIn("client_key=ck_test_123", url)
        self.assertIn(
            "redirect_uri=https%3A%2F%2Fharold20808.github.io%2Fsauce_autopublish%2Fcallback%2F",
            url,
        )
        self.assertIn("scope=user.info.basic%2Cvideo.upload%2Cvideo.publish", url)
        self.assertIn(f"code_challenge={expected_challenge}", url)
        self.assertIn("code_challenge_method=S256", url)
        self.assertEqual(state, "st_abc")
        self.assertEqual(generated_verifier, verifier)

        code = auth_tiktok.extract_code_from_input(
            "https://localhost:8000/callback?code=act_code%2A123&scopes=user.info.basic&state=st_abc"
        )
        self.assertEqual(code, "act_code*123")

        with self.assertRaises(ValueError):
            auth_tiktok.extract_code_from_input(
                "https://localhost:8000/callback?error=access_denied&error_description=User+cancelled"
            )

    def test_exchange_code_sends_code_verifier(self):
        import auth_tiktok

        session = MagicMock()
        session.post.return_value = FakeResponse(
            200,
            {"access_token": "act.123", "refresh_token": "rft.456", "expires_in": 86400},
        )
        res = auth_tiktok.exchange_code_for_tokens(
            client_key="ck",
            client_secret="cs",
            code="auth_code_1",
            code_verifier="verifier_xyz_123",
            session=session,
        )
        self.assertEqual(res["access_token"], "act.123")
        sent_data = session.post.call_args.kwargs["data"]
        self.assertEqual(sent_data["code_verifier"], "verifier_xyz_123")
        self.assertEqual(sent_data["grant_type"], "authorization_code")

    def test_update_env_vars_preserves_existing_keys(self):
        import auth_tiktok

        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text(
                "LYRA_ROOT_FOLDER_ID=lyra123\nTIKTOK_ACCESS_TOKEN=old\n",
                encoding="utf-8",
            )
            auth_tiktok.update_env_vars(
                env_file,
                {"TIKTOK_ACCESS_TOKEN": "new_acc", "TIKTOK_REFRESH_TOKEN": "new_ref"},
            )
            content = env_file.read_text(encoding="utf-8")
            self.assertIn("LYRA_ROOT_FOLDER_ID=lyra123", content)
            self.assertIn("TIKTOK_ACCESS_TOKEN=new_acc", content)
            self.assertIn("TIKTOK_REFRESH_TOKEN=new_ref", content)
            self.assertNotIn("TIKTOK_ACCESS_TOKEN=old", content)


if __name__ == "__main__":
    unittest.main()
