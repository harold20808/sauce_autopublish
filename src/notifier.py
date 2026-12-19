"""Notificador por Telegram para reportar ejecuciones de El Refugio del Sauce."""

from __future__ import annotations

import html
import json
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import requests

from src.meta_publisher import PublishResult

TELEGRAM_API_BASE = "https://api.telegram.org"
TELEGRAM_MAX_LEN = 4096
TELEGRAM_MAX_VIDEO_BYTES = 50 * 1024 * 1024


@dataclass
class VideoExecutionReport:
    """Resumen por video procesado durante una ejecución."""

    title: str
    filename: str
    results: list[PublishResult] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    moved_to_folder: str | None = None


class TelegramNotifier:
    """Envía resúmenes claros en HTML a un chat de Telegram."""

    def __init__(
        self,
        bot_token: str | None = None,
        chat_id: str | None = None,
        session: requests.Session | None = None,
    ) -> None:
        self.bot_token = (bot_token or "").strip()
        self.chat_id = (chat_id or "").strip()
        self.session = session or requests.Session()

    @property
    def is_configured(self) -> bool:
        return bool(self.bot_token and self.chat_id)

    def format_execution_summary(
        self,
        target_date: date,
        video_reports: list[VideoExecutionReport],
        *,
        warnings: list[str] | None = None,
        fatal_error: str | None = None,
        dry_run: bool = False,
        month_folder: str | None = None,
        folder_label: str | None = None,
    ) -> str:
        """Construye un mensaje legible en HTML para Telegram."""
        date_str = target_date.strftime("%d/%m/%Y")
        header = "🌿 <b>El Refugio del Sauce — Autopublish</b>"
        if dry_run:
            header += " <i>(MODO PRUEBA / DRY-RUN)</i>"

        lines: list[str] = [header, f"📅 Fecha (Perú): <b>{html.escape(date_str)}</b>"]
        if folder_label:
            lines.append(f"📁 Carpeta: <code>{html.escape(folder_label)}</code>")
        elif month_folder:
            lines.append(f"📁 Carpeta: <code>Lyra/Sauce/{html.escape(month_folder)}</code>")
        lines.append("")

        if fatal_error:
            lines.append(f"🚨 <b>Error crítico:</b> {html.escape(fatal_error)}")
            lines.append("")

        if not video_reports and not fatal_error:
            lines.append("ℹ️ No hubo videos nuevos para publicar en esta fecha.")
        else:
            for report in video_reports:
                lines.append(f"🎬 <b>{html.escape(report.title)}</b>")
                lines.append(f"📄 Archivo: <code>{html.escape(report.filename)}</code>")

                for res in report.results:
                    plat = html.escape(res.platform)
                    if (
                        res.skipped
                        and res.platform == "TikTok"
                        and (res.note or "").strip()
                        in {"Publicación manual", "Deshabilitado (ENABLE_TIKTOK=False)"}
                    ):
                        lines.append(f"  ✅ <b>{plat}:</b> Publicación manual")
                    elif res.skipped:
                        reason = html.escape(res.note or "Ya publicado / No pendiente")
                        lines.append(f"  ⏭️ <b>{plat}:</b> Omitido ({reason})")
                    elif res.success:
                        url_part = ""
                        if res.url and res.url.startswith("http"):
                            safe_url = html.escape(res.url, quote=True)
                            url_part = f' — <a href="{safe_url}">Ver publicación</a>'
                        elif res.url:
                            url_part = f" — <code>{html.escape(res.url)}</code>"
                        note_part = f" <i>({html.escape(res.note)})</i>" if res.note else ""
                        lines.append(f"  ✅ <b>{plat}:</b> Publicado{url_part}{note_part}")
                    else:
                        err = html.escape((res.error or "Error desconocido")[:300])
                        lines.append(f"  ❌ <b>{plat}:</b> Error — {err}")

                if report.moved_to_folder:
                    lines.append(
                        f"  📦 <b>Drive:</b> Movido a <code>{html.escape(report.moved_to_folder)}</code>"
                    )

                for note in report.notes:
                    lines.append(f"  ⚠️ {html.escape(note)}")
                lines.append("")

        for warn in warnings or []:
            lines.append(f"⚠️ {html.escape(warn)}")

        message = "\n".join(lines).strip()
        if len(message) > TELEGRAM_MAX_LEN:
            suffix = "\n... [resumen truncado]"
            message = message[: TELEGRAM_MAX_LEN - len(suffix)] + suffix
        return message

    def send_message(self, html_text: str) -> bool:
        """Envía un mensaje HTML al chat configurado."""
        if not self.is_configured:
            return False

        endpoint = f"{TELEGRAM_API_BASE}/bot{self.bot_token}/sendMessage"
        payload = {
            "chat_id": self.chat_id,
            "text": html_text[:TELEGRAM_MAX_LEN],
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        try:
            response = self.session.post(endpoint, json=payload, timeout=30)
            if response.status_code >= 400:
                print(
                    f"[Telegram] Error HTTP {response.status_code} enviando notificación: "
                    f"{response.text[:200]}"
                )
                return False
            data = response.json()
            if not data.get("ok", False):
                print(f"[Telegram] Respuesta no ok: {data}")
                return False
            return True
        except Exception as exc:
            safe_err = str(exc).replace(self.bot_token, "***") if self.bot_token else str(exc)
            print(f"[Telegram] No se pudo enviar la notificación: {safe_err}")
            return False

    def send_plain_text(
        self,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
    ) -> bool:
        """Envía texto plano literal (sin parse_mode) para copiar y pegar sin alterar el contenido."""
        if not self.is_configured:
            return False

        endpoint = f"{TELEGRAM_API_BASE}/bot{self.bot_token}/sendMessage"
        payload: dict[str, Any] = {
            "chat_id": self.chat_id,
            "text": text[:TELEGRAM_MAX_LEN],
            "disable_web_page_preview": True,
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        try:
            response = self.session.post(endpoint, json=payload, timeout=30)
            if response.status_code >= 400:
                print(
                    f"[Telegram] Error HTTP {response.status_code} enviando texto plano: "
                    f"{response.text[:200]}"
                )
                return False
            data = response.json()
            if not data.get("ok", False):
                print(f"[Telegram] Respuesta no ok (sendMessage texto plano): {data}")
                return False
            return True
        except Exception as exc:
            safe_err = str(exc).replace(self.bot_token, "***") if self.bot_token else str(exc)
            print(f"[Telegram] No se pudo enviar el texto plano: {safe_err}")
            return False

    def send_video(
        self,
        video_path: Path,
        *,
        supports_streaming: bool = True,
        reply_markup: dict[str, Any] | None = None,
    ) -> bool:
        """Envía un archivo de video .mp4 al chat mediante sendVideo."""
        if not self.is_configured:
            return False

        endpoint = f"{TELEGRAM_API_BASE}/bot{self.bot_token}/sendVideo"
        data_fields = {
            "chat_id": self.chat_id,
            "supports_streaming": "true" if supports_streaming else "false",
        }
        if reply_markup is not None:
            data_fields["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
        try:
            with video_path.open("rb") as fh:
                response = self.session.post(
                    endpoint,
                    data=data_fields,
                    files={"video": (video_path.name, fh, "video/mp4")},
                    timeout=300,
                )
            if response.status_code >= 400:
                print(
                    f"[Telegram] Error HTTP {response.status_code} enviando video: "
                    f"{response.text[:200]}"
                )
                return False
            data = response.json()
            if not data.get("ok", False):
                print(f"[Telegram] Respuesta no ok (sendVideo): {data}")
                return False
            return True
        except Exception as exc:
            safe_err = str(exc).replace(self.bot_token, "***") if self.bot_token else str(exc)
            print(f"[Telegram] No se pudo enviar el video: {safe_err}")
            return False

    def send_tiktok_manual_package(
        self,
        *,
        caption: str,
        video_path: Path | None = None,
        drive_url: str | None = None,
        scheduled_date: str | None = None,
    ) -> bool:
        """Envía el copy limpio para copiar/pegar y el video (<50 MB) o enlace de Drive con botón inline."""
        if not self.is_configured:
            return False

        ok = True
        clean_caption = (caption or "").strip()
        if clean_caption:
            ok = self.send_plain_text(clean_caption) and ok

        clean_date = (scheduled_date or "").strip()
        reply_markup: dict[str, Any] | None = (
            {
                "inline_keyboard": [
                    [
                        {
                            "text": "✅ Subido a TikTok",
                            "callback_data": f"tt_done:{clean_date}",
                        }
                    ]
                ]
            }
            if clean_date
            else None
        )

        clean_drive_url = (drive_url or "").strip()
        can_send_video = False
        if video_path is not None:
            try:
                if video_path.exists():
                    size_bytes = video_path.stat().st_size
                    can_send_video = 0 < size_bytes < TELEGRAM_MAX_VIDEO_BYTES
            except OSError:
                can_send_video = False

        if can_send_video and video_path is not None:
            video_sent = self.send_video(video_path, reply_markup=reply_markup)
            if not video_sent and clean_drive_url:
                video_sent = self.send_plain_text(clean_drive_url, reply_markup=reply_markup)
            ok = video_sent and ok
        elif clean_drive_url:
            ok = self.send_plain_text(clean_drive_url, reply_markup=reply_markup) and ok

        return ok

    def send_execution_summary(
        self,
        target_date: date,
        video_reports: list[VideoExecutionReport],
        *,
        warnings: list[str] | None = None,
        fatal_error: str | None = None,
        dry_run: bool = False,
        month_folder: str | None = None,
        folder_label: str | None = None,
    ) -> bool:
        """Formatea y envía el resumen final de ejecución."""
        html_text = self.format_execution_summary(
            target_date=target_date,
            video_reports=video_reports,
            warnings=warnings,
            fatal_error=fatal_error,
            dry_run=dry_run,
            month_folder=month_folder,
            folder_label=folder_label,
        )
        return self.send_message(html_text)
