"""Orquestador principal de publicación automática para El Refugio del Sauce."""

from __future__ import annotations

import os
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

from src.drive_sheets import (
    MONTH_NAMES_ES,
    MONTH_SHORT_ES,
    DriveSheetsManager,
    DriveVideoFile,
    build_caption,
    get_peru_date,
    get_peru_now,
    is_pending,
    is_row_fully_published,
    merge_publication_urls,
    normalize_date_str,
    update_error_notes,
)
from src.meta_publisher import MetaPublisher, PublishResult
from src.notifier import TelegramNotifier, VideoExecutionReport
from src.tiktok_publisher import TikTokPublisher

ENABLE_TIKTOK = False


@dataclass
class TikTokManualPackage:
    """Datos para enviar el copy y el video/enlace listo para publicación manual en TikTok."""

    caption: str
    video_path: Path | None
    drive_file_id: str
    filename: str
    scheduled_date: str


PLATFORM_SPECS = (
    ("Instagram", "Estado_IG", "IG"),
    ("Facebook", "Estado_FB", "FB"),
    ("TikTok", "Estado_TikTok", "TikTok"),
)


def _active_state_columns() -> tuple[str, ...]:
    """Devuelve las columnas de estado de las plataformas activas."""
    return tuple(
        state_col
        for platform_name, state_col, _ in PLATFORM_SPECS
        if platform_name != "TikTok" or ENABLE_TIKTOK
    )


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "si", "sí", "on"}


def _build_publishers() -> tuple[MetaPublisher, TikTokPublisher]:
    meta_token = (os.getenv("META_ACCESS_TOKEN") or "").strip()
    ig_token = (os.getenv("IG_ACCESS_TOKEN") or meta_token).strip()
    fb_token = (os.getenv("FB_PAGE_ACCESS_TOKEN") or meta_token).strip()

    meta = MetaPublisher(
        ig_user_id=os.getenv("IG_USER_ID"),
        fb_page_id=os.getenv("FB_PAGE_ID"),
        ig_access_token=ig_token,
        fb_page_access_token=fb_token,
        api_version=os.getenv("META_API_VERSION") or "v22.0",
        error_log_path=Path(os.getenv("META_ERROR_LOG_PATH") or "logs/meta_instagram_errors.log"),
    )

    tiktok = TikTokPublisher(
        access_token=os.getenv("TIKTOK_ACCESS_TOKEN"),
        privacy_level=os.getenv("TIKTOK_PRIVACY_LEVEL") or "SELF_ONLY",
        client_key=os.getenv("TIKTOK_CLIENT_KEY"),
        client_secret=os.getenv("TIKTOK_CLIENT_SECRET"),
        refresh_token=os.getenv("TIKTOK_REFRESH_TOKEN"),
    )
    return meta, tiktok


def _is_platform_configured(
    platform_name: str,
    meta_publisher: MetaPublisher,
) -> bool:
    """Indica si una plataforma de Meta tiene sus credenciales mínimas configuradas."""
    if platform_name == "Instagram":
        return bool(meta_publisher.ig_user_id and meta_publisher.ig_access_token)
    if platform_name == "Facebook":
        return bool(meta_publisher.fb_page_id and meta_publisher.fb_page_access_token)
    return True


def _archive_published_video(
    drive_sheets: DriveSheetsManager,
    video: DriveVideoFile,
    videos_folder_id: str,
    sauce_folder_id: str | None,
    report: VideoExecutionReport,
) -> None:
    """Mueve el .mp4 a la carpeta PUBLICADOS si el movimiento no falla."""
    try:
        dest_name = drive_sheets.move_video_to_published_folder(
            video.file_id,
            videos_folder_id=videos_folder_id,
            sauce_folder_id=sauce_folder_id,
        )
        if dest_name:
            report.moved_to_folder = dest_name
            print(f"[Sauce] {video.name}: Movido en Drive a '{dest_name}'.")
    except Exception as exc:
        print(f"[Sauce] {video.name}: Aviso - no se pudo mover a PUBLICADOS: {exc}")
        report.notes.append(f"No se pudo mover el .mp4 a PUBLICADOS: {exc}")


def run_autopublish() -> int:
    """Ejecuta el ciclo completo de lectura en Drive/Sheets, publicación y notificación."""
    dry_run = _env_bool("DRY_RUN", default=False)
    notify_on_empty = _env_bool("TELEGRAM_NOTIFY_ON_EMPTY", default=True)
    auto_register_missing = _env_bool("AUTO_REGISTER_MISSING_ROWS", default=False)

    notifier = TelegramNotifier(
        bot_token=os.getenv("TELEGRAM_BOT_TOKEN"),
        chat_id=os.getenv("TELEGRAM_CHAT_ID"),
    )

    target_date = get_peru_date(os.getenv("TARGET_DATE"))
    folder_label = "Lyra/Sauce"
    video_reports: list[VideoExecutionReport] = []
    warnings: list[str] = []
    has_errors = False

    print(
        f"[Sauce] Iniciando ejecución para {target_date.isoformat()} "
        f"(dry_run={dry_run})."
    )

    try:
        drive_sheets = DriveSheetsManager(
            lyra_root_folder_id=os.getenv("LYRA_ROOT_FOLDER_ID", ""),
            credentials_json=os.getenv("GOOGLE_CREDENTIALS_JSON", ""),
            sauce_sheet_id=os.getenv("SAUCE_SHEET_ID"),
            sauce_videos_folder_id=os.getenv("SAUCE_VIDEOS_FOLDER_ID"),
            sauce_published_folder_id=os.getenv("SAUCE_PUBLISHED_FOLDER_ID"),
        )
        sauce_folder_id: str | None = None
        if not drive_sheets.sauce_sheet_id or not drive_sheets.sauce_videos_folder_id:
            sauce_folder_id = drive_sheets.get_sauce_folder_id()

        videos_folder_id = drive_sheets.get_videos_folder_id(sauce_folder_id)
        folder_name = drive_sheets.get_folder_display_name(videos_folder_id)
        folder_label = f"Lyra/{folder_name}"

        sheet_ctx = drive_sheets.get_or_create_control_sheet(sauce_folder_id)
        if sheet_ctx.created_now:
            warnings.append(
                f"Se creó automáticamente el Google Sheet '{sheet_ctx.tab_name}' "
                f"(ID: {sheet_ctx.spreadsheet_id}) dentro de Lyra/Sauce."
            )

        rows = drive_sheets.read_sheet_rows(sheet_ctx)
        videos = drive_sheets.find_videos_for_date(target_date, sauce_folder_id=videos_folder_id)
        month_abbr = MONTH_SHORT_ES[target_date.month]
        month_name = MONTH_NAMES_ES[target_date.month]

        if not videos:
            print(
                f"[Sauce] No se encontraron archivos .mp4 en {folder_label} "
                f"(carpeta '{month_name}', subcarpetas '*{month_abbr}' o raíz)."
            )
            if notify_on_empty and notifier.is_configured:
                notifier.send_execution_summary(
                    target_date=target_date,
                    video_reports=[],
                    warnings=warnings,
                    dry_run=dry_run,
                    folder_label=folder_label,
                )
            return 0

        print(
            f"[Sauce] Se encontraron {len(videos)} archivo(s) .mp4 en {folder_label}."
        )

        meta_publisher, tiktok_publisher = _build_publishers()
        tiktok_packages: list[TikTokManualPackage] = []

        with tempfile.TemporaryDirectory(prefix="sauce_autopublish_") as tmp_dir:
            tmp_root = Path(tmp_dir)

            for video in videos:
                display_path = (
                    f"{video.subfolder_name}/{video.name}"
                    if video.subfolder_name
                    else video.name
                )
                report = VideoExecutionReport(title=video.title, filename=display_path)
                row = drive_sheets.find_matching_row(
                    rows=rows,
                    video=video,
                    target_date=target_date,
                    total_videos_today=len(videos),
                )

                if row is None:
                    if auto_register_missing and not dry_run:
                        row = drive_sheets.append_row_for_video(
                            ctx=sheet_ctx,
                            video=video,
                            target_date=target_date,
                            default_status="Pendiente",
                        )
                        rows.append(row)
                        report.notes.append(
                            "Video no estaba en el Sheet; se registró fila automática con estado Pendiente."
                        )
                    else:
                        msg = (
                            "No existe fila en el Google Sheet para este video; "
                            "se omitió para evitar publicar sin copy."
                        )
                        report.notes.append(msg)
                        video_reports.append(report)
                        print(f"[Sauce] {display_path}: {msg}")
                        continue

                row_date = normalize_date_str(
                    row.get("Fecha_Programada"), reference_year=target_date.year
                )
                if row_date is not None and row_date != target_date:
                    msg = f"Programado para {row_date.isoformat()}."
                    report.notes.append(msg)
                    video_reports.append(report)
                    print(f"[Sauce] {display_path}: {msg} Omitido.")
                    continue
                if (
                    row_date is None
                    and video.day is not None
                    and (
                        video.day != target_date.day
                        or (video.month_short and video.month_short != month_abbr)
                    )
                ):
                    msg = f"Subcarpeta programada para {video.day} {video.month_short}."
                    report.notes.append(msg)
                    video_reports.append(report)
                    print(f"[Sauce] {display_path}: {msg} Omitido.")
                    continue

                pending_platforms: list[tuple[str, str, str]] = []
                for platform_name, state_col, short_label in PLATFORM_SPECS:
                    if platform_name == "TikTok" and not ENABLE_TIKTOK:
                        report.results.append(
                            PublishResult(
                                platform=platform_name,
                                success=True,
                                skipped=True,
                                note="Publicación manual",
                            )
                        )
                        print(
                            f"[Sauce] {video.name} -> {platform_name}: Omitido "
                            "(ENABLE_TIKTOK=False)."
                        )
                        continue
                    current_state = row.get(state_col)
                    if not is_pending(current_state):
                        status_label = current_state or "vacío"
                        report.results.append(
                            PublishResult(
                                platform=platform_name,
                                success=True,
                                skipped=True,
                                note=f"Estado: {status_label}",
                            )
                        )
                    elif not _is_platform_configured(platform_name, meta_publisher):
                        report.results.append(
                            PublishResult(
                                platform=platform_name,
                                success=True,
                                skipped=True,
                                note="Credenciales de Meta no configuradas",
                            )
                        )
                        print(
                            f"[Sauce] {video.name} -> {platform_name}: Omitido "
                            "(credenciales de Meta no configuradas)."
                        )
                    else:
                        pending_platforms.append((platform_name, state_col, short_label))

                if not pending_platforms:
                    if is_row_fully_published(
                    row,
                    state_columns=_active_state_columns(),
                    available_headers=sheet_ctx.headers,
                ):
                        if dry_run:
                            print(
                                f"[Sauce] DRY_RUN {video.name}: Publicado en todas las redes activas; "
                                "se movería a PUBLICADOS."
                            )
                        else:
                            _archive_published_video(
                                drive_sheets=drive_sheets,
                                video=video,
                                videos_folder_id=videos_folder_id,
                                sauce_folder_id=sauce_folder_id,
                                report=report,
                            )
                    else:
                        print(
                            f"[Sauce] {video.name}: Sin plataformas pendientes ejecutables; omitido."
                        )
                    video_reports.append(report)
                    continue

                caption = build_caption(
                    copy_descripcion=row.get("Copy_Descripcion"),
                    hashtags=row.get("Hashtags"),
                    fallback_title=row.get("Titulo") or video.title,
                )

                if dry_run:
                    for platform_name, _, _ in pending_platforms:
                        report.results.append(
                            PublishResult(
                                platform=platform_name,
                                success=True,
                                skipped=True,
                                note="DRY_RUN activo (pendiente por publicar)",
                            )
                        )
                    video_reports.append(report)
                    print(
                        f"[Sauce] DRY_RUN {video.name}: Se publicarían "
                        f"{[p[0] for p in pending_platforms]}."
                    )
                    continue

                local_video_path = tmp_root / video.name
                print(f"[Sauce] Descargando {video.name} desde Drive...")
                drive_sheets.download_video(video.file_id, local_video_path)

                want_tiktok_package = (not ENABLE_TIKTOK) and is_pending(row.get("Estado_TikTok"))
                normalized_ig_path: Path | None = None

                for platform_name, state_col, short_label in pending_platforms:
                    if platform_name == "Instagram":
                        if want_tiktok_package:
                            result = meta_publisher.publish_instagram_reel(
                                local_video_path,
                                caption,
                                keep_normalized=True,
                            )
                        else:
                            result = meta_publisher.publish_instagram_reel(local_video_path, caption)
                        if result.normalized_video_path is not None:
                            normalized_ig_path = result.normalized_video_path
                    elif platform_name == "Facebook":
                        result = meta_publisher.publish_facebook_reel(local_video_path, caption)
                    elif platform_name == "TikTok" and ENABLE_TIKTOK:
                        result = tiktok_publisher.publish_video(local_video_path, caption)
                    else:
                        continue

                    report.results.append(result)
                    now_str = get_peru_now().strftime("%Y-%m-%d %H:%M")

                    if result.skipped:
                        print(
                            f"[Sauce] {video.name} -> {platform_name}: Omitido "
                            f"({result.note or 'sin detalle'})."
                        )
                    elif result.success:
                        updates: dict[str, str] = {
                            state_col: "Publicado",
                            "Notas_Error": update_error_notes(
                                row.get("Notas_Error"),
                                short_label,
                                None,
                                now_str,
                            ),
                        }
                        if not row.get("Archivo_MP4"):
                            updates["Archivo_MP4"] = video.name
                        if result.url:
                            updates["URL_Publicacion"] = merge_publication_urls(
                                row.get("URL_Publicacion"),
                                short_label,
                                result.url,
                            )
                        drive_sheets.update_row_fields(sheet_ctx, row, updates)
                        print(f"[Sauce] {video.name} -> {platform_name}: Publicado.")
                    else:
                        has_errors = True
                        updates = {
                            "Notas_Error": update_error_notes(
                                row.get("Notas_Error"),
                                short_label,
                                result.error or "Error desconocido",
                                now_str,
                            )
                        }
                        drive_sheets.update_row_fields(sheet_ctx, row, updates)
                        print(
                            f"[Sauce] {video.name} -> {platform_name}: ERROR - {result.error}"
                        )

                if is_row_fully_published(
                    row,
                    state_columns=_active_state_columns(),
                    available_headers=sheet_ctx.headers,
                ):
                    _archive_published_video(
                        drive_sheets=drive_sheets,
                        video=video,
                        videos_folder_id=videos_folder_id,
                        sauce_folder_id=sauce_folder_id,
                        report=report,
                    )

                video_reports.append(report)

                # Limpiar archivos temporales según si se enviará paquete manual para TikTok
                if want_tiktok_package:
                    chosen_path: Path | None = None
                    if normalized_ig_path is not None and normalized_ig_path.exists():
                        chosen_path = normalized_ig_path
                        try:
                            if local_video_path.exists():
                                local_video_path.unlink()
                        except OSError:
                            pass
                    elif local_video_path.exists():
                        chosen_path = local_video_path
                    tiktok_packages.append(
                        TikTokManualPackage(
                            caption=caption,
                            video_path=chosen_path,
                            drive_file_id=video.file_id,
                            filename=video.name,
                            scheduled_date=(row_date or target_date).isoformat(),
                        )
                    )
                else:
                    for temp_candidate in (local_video_path, normalized_ig_path):
                        if temp_candidate is not None:
                            try:
                                if temp_candidate.exists():
                                    temp_candidate.unlink()
                            except OSError:
                                pass

            if notifier.is_configured:
                notifier.send_execution_summary(
                    target_date=target_date,
                    video_reports=video_reports,
                    warnings=warnings,
                    dry_run=dry_run,
                    folder_label=folder_label,
                )

            if not ENABLE_TIKTOK and not dry_run:
                for pkg in tiktok_packages:
                    try:
                        if notifier.is_configured:
                            drive_url = f"https://drive.google.com/file/d/{pkg.drive_file_id}/view"
                            notifier.send_tiktok_manual_package(
                                caption=pkg.caption,
                                video_path=pkg.video_path,
                                drive_url=drive_url,
                                scheduled_date=pkg.scheduled_date,
                            )
                    finally:
                        if pkg.video_path is not None:
                            try:
                                if pkg.video_path.exists():
                                    pkg.video_path.unlink()
                            except OSError:
                                pass

        return 1 if has_errors else 0

    except Exception as exc:
        print(f"[Sauce] Error fatal durante la ejecución: {exc}")
        if notifier.is_configured:
            notifier.send_execution_summary(
                target_date=target_date,
                video_reports=video_reports,
                warnings=warnings,
                fatal_error=str(exc),
                dry_run=dry_run,
                folder_label=folder_label,
            )
        return 1


def main() -> int:
    return run_autopublish()


if __name__ == "__main__":
    sys.exit(main())
