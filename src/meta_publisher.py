"""Publicador para Instagram Reels y Facebook Reels vía Meta Graph API."""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

META_GRAPH_BASE = "https://graph.facebook.com"


@dataclass
class PublishResult:
    """Resultado estandarizado de publicación por plataforma."""

    platform: str
    success: bool
    url: str | None = None
    media_id: str | None = None
    error: str | None = None
    skipped: bool = False
    note: str | None = None


class MetaPublishError(Exception):
    """Error controlado durante una llamada o subida a Meta Graph API."""


def _extract_meta_error(response: requests.Response) -> str:
    """Extrae un mensaje de error claro desde la respuesta de Meta sin exponer tokens."""
    try:
        payload = response.json()
    except ValueError:
        text = (response.text or "").strip()
        return f"HTTP {response.status_code}: {text[:250]}"

    if isinstance(payload, dict):
        err = payload.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or "Error desconocido en Meta"
            code = err.get("code")
            subcode = err.get("error_subcode")
            user_msg = err.get("error_user_msg")
            parts = [f"HTTP {response.status_code}"]
            if code is not None:
                parts.append(f"code={code}")
            if subcode is not None:
                parts.append(f"subcode={subcode}")
            detail = f"{msg} ({user_msg})" if user_msg else str(msg)
            return f"{' '.join(parts)}: {detail}"

        debug_info = payload.get("debug_info")
        if isinstance(debug_info, dict) and debug_info.get("message"):
            return f"HTTP {response.status_code}: {debug_info['message']}"

    return f"HTTP {response.status_code}: {str(payload)[:250]}"


class MetaPublisher:
    """Publica Reels en Instagram y en Página de Facebook usando subida binaria directa."""

    def __init__(
        self,
        ig_user_id: str | None = None,
        fb_page_id: str | None = None,
        ig_access_token: str | None = None,
        fb_page_access_token: str | None = None,
        api_version: str = "v22.0",
        poll_interval: int = 10,
        max_wait_seconds: int = 300,
        session: requests.Session | None = None,
    ) -> None:
        self.ig_user_id = (ig_user_id or "").strip()
        self.fb_page_id = (fb_page_id or "").strip()
        self.ig_access_token = (ig_access_token or "").strip()
        self.fb_page_access_token = (fb_page_access_token or "").strip()
        self.api_version = (api_version or "v22.0").strip()
        self.poll_interval = max(1, int(poll_interval))
        self.max_wait_seconds = max(10, int(max_wait_seconds))
        self.session = session or requests.Session()

    def _graph_url(self, path: str) -> str:
        clean_path = path.lstrip("/")
        return f"{META_GRAPH_BASE}/{self.api_version}/{clean_path}"

    def _request_json(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        timeout: int = 60,
    ) -> dict[str, Any]:
        try:
            response = self.session.request(
                method,
                url,
                params=params,
                data=data,
                timeout=timeout,
            )
        except requests.RequestException as exc:
            raise MetaPublishError(f"Error de red al conectar con Meta: {exc}") from exc

        if response.status_code >= 400:
            raise MetaPublishError(_extract_meta_error(response))

        try:
            payload = response.json()
        except ValueError as exc:
            raise MetaPublishError(
                f"Respuesta no JSON desde Meta (HTTP {response.status_code})."
            ) from exc

        if isinstance(payload, dict) and "error" in payload:
            raise MetaPublishError(_extract_meta_error(response))
        return payload if isinstance(payload, dict) else {"data": payload}

    def _upload_binary_to_rupload(
        self,
        upload_uri: str,
        video_path: Path,
        access_token: str,
    ) -> dict[str, Any]:
        file_size = video_path.stat().st_size
        if file_size <= 0:
            raise MetaPublishError(f"El archivo de video está vacío: {video_path.name}")

        headers = {
            "Authorization": f"OAuth {access_token}",
            "offset": "0",
            "file_size": str(file_size),
            "Content-Type": "application/octet-stream",
        }
        try:
            with video_path.open("rb") as video_stream:
                response = self.session.post(
                    upload_uri,
                    headers=headers,
                    data=video_stream,
                    timeout=300,
                )
        except requests.RequestException as exc:
            raise MetaPublishError(f"Error subiendo binario a Meta rupload: {exc}") from exc

        if response.status_code >= 400:
            raise MetaPublishError(_extract_meta_error(response))

        try:
            payload = response.json()
            return payload if isinstance(payload, dict) else {}
        except ValueError:
            return {"raw": response.text}

    def _wait_for_ig_container(self, container_id: str, token: str) -> None:
        deadline = time.monotonic() + self.max_wait_seconds
        while True:
            status_data = self._request_json(
                "GET",
                self._graph_url(container_id),
                params={
                    "fields": "status_code,status",
                    "access_token": token,
                },
            )
            status_code = str(status_data.get("status_code") or "").upper()
            if status_code == "FINISHED":
                return
            if status_code in {"ERROR", "EXPIRED"}:
                detail = status_data.get("status") or status_code
                raise MetaPublishError(
                    f"El contenedor de Instagram ({container_id}) falló en procesamiento: {detail}"
                )

            if time.monotonic() >= deadline:
                raise MetaPublishError(
                    f"Tiempo de espera agotado ({self.max_wait_seconds}s) procesando Reel en Instagram "
                    f"(último estado: {status_code or 'DESCONOCIDO'})."
                )
            time.sleep(self.poll_interval)

    def _fetch_ig_permalink(self, media_id: str, token: str) -> str | None:
        try:
            data = self._request_json(
                "GET",
                self._graph_url(media_id),
                params={"fields": "permalink", "access_token": token},
                timeout=30,
            )
            permalink = data.get("permalink")
            return str(permalink) if permalink else None
        except MetaPublishError:
            return None

    def _fetch_fb_permalink(self, video_id: str, token: str) -> str:
        fallback = f"https://www.facebook.com/reel/{video_id}"
        try:
            data = self._request_json(
                "GET",
                self._graph_url(video_id),
                params={"fields": "permalink_url", "access_token": token},
                timeout=30,
            )
            permalink = str(data.get("permalink_url") or "").strip()
            if not permalink:
                return fallback
            if permalink.startswith("/"):
                return f"https://www.facebook.com{permalink}"
            return permalink
        except MetaPublishError:
            return fallback

    def publish_instagram_reel(self, video_path: Path, caption: str) -> PublishResult:
        """Sube y publica un Reel en Instagram mediante upload_type=resumable."""
        if not self.ig_user_id:
            return PublishResult(
                platform="Instagram",
                success=False,
                error="Falta configurar IG_USER_ID.",
            )
        if not self.ig_access_token:
            return PublishResult(
                platform="Instagram",
                success=False,
                error="Falta configurar META_ACCESS_TOKEN o IG_ACCESS_TOKEN.",
            )

        try:
            init_data = self._request_json(
                "POST",
                self._graph_url(f"{self.ig_user_id}/media"),
                data={
                    "media_type": "REELS",
                    "upload_type": "resumable",
                    "caption": caption[:2200],
                    "share_to_feed": "true",
                    "access_token": self.ig_access_token,
                },
            )
            container_id = str(init_data.get("id") or "")
            upload_uri = str(init_data.get("uri") or "")
            if not container_id or not upload_uri:
                raise MetaPublishError(
                    f"Respuesta inesperada creando contenedor IG: {init_data}"
                )

            self._upload_binary_to_rupload(upload_uri, video_path, self.ig_access_token)
            self._wait_for_ig_container(container_id, self.ig_access_token)

            publish_data = self._request_json(
                "POST",
                self._graph_url(f"{self.ig_user_id}/media_publish"),
                data={
                    "creation_id": container_id,
                    "access_token": self.ig_access_token,
                },
            )
            media_id = str(publish_data.get("id") or container_id)
            permalink = self._fetch_ig_permalink(media_id, self.ig_access_token)
            return PublishResult(
                platform="Instagram",
                success=True,
                media_id=media_id,
                url=permalink or f"ig_media:{media_id}",
            )
        except Exception as exc:
            return PublishResult(
                platform="Instagram",
                success=False,
                error=str(exc),
            )

    def publish_facebook_reel(self, video_path: Path, description: str) -> PublishResult:
        """Publica un Reel en la Página de Facebook usando el flujo start -> upload -> finish."""
        if not self.fb_page_id:
            return PublishResult(
                platform="Facebook",
                success=False,
                error="Falta configurar FB_PAGE_ID.",
            )
        if not self.fb_page_access_token:
            return PublishResult(
                platform="Facebook",
                success=False,
                error="Falta configurar META_ACCESS_TOKEN o FB_PAGE_ACCESS_TOKEN.",
            )

        try:
            start_data = self._request_json(
                "POST",
                self._graph_url(f"{self.fb_page_id}/video_reels"),
                data={
                    "upload_phase": "start",
                    "access_token": self.fb_page_access_token,
                },
            )
            video_id = str(start_data.get("video_id") or "")
            upload_url = str(start_data.get("upload_url") or "")
            if not video_id or not upload_url:
                raise MetaPublishError(
                    f"Respuesta inesperada iniciando Reel en Facebook: {start_data}"
                )

            self._upload_binary_to_rupload(upload_url, video_path, self.fb_page_access_token)

            finish_data = self._request_json(
                "POST",
                self._graph_url(f"{self.fb_page_id}/video_reels"),
                data={
                    "upload_phase": "finish",
                    "video_id": video_id,
                    "video_state": "PUBLISHED",
                    "description": description[:63206],
                    "access_token": self.fb_page_access_token,
                },
            )
            if not finish_data.get("success", True):
                raise MetaPublishError(f"Facebook no confirmó el cierre del Reel: {finish_data}")

            permalink = self._fetch_fb_permalink(video_id, self.fb_page_access_token)
            return PublishResult(
                platform="Facebook",
                success=True,
                media_id=video_id,
                url=permalink,
            )
        except Exception as exc:
            return PublishResult(
                platform="Facebook",
                success=False,
                error=str(exc),
            )
