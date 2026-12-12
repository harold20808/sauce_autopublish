"""Publicador para TikTok Content Posting API v2 (FILE_UPLOAD por chunks)."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import requests

from src.meta_publisher import PublishResult

TIKTOK_API_BASE = "https://open.tiktokapis.com"
DEFAULT_CHUNK_BYTES = 10 * 1024 * 1024  # 10 MB (rango válido TikTok: 5 MB a 64 MB)
MAX_SINGLE_CHUNK_BYTES = 64 * 1024 * 1024  # 64 MB
MAX_CHUNK_COUNT = 1000

ALLOWED_PRIVACY_LEVELS = {
    "SELF_ONLY",
    "PUBLIC_TO_EVERYONE",
    "MUTUAL_FOLLOW_FRIENDS",
    "FOLLOWER_OF_CREATOR",
}


class TikTokPublishError(Exception):
    """Error controlado durante el flujo de publicación en TikTok API v2."""

    def __init__(self, message: str, *, code: str | None = None, status_code: int | None = None):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


def calculate_tiktok_chunks(video_size: int) -> tuple[int, int]:
    """Calcula (chunk_size, total_chunk_count) siguiendo la regla floor de TikTok.

    - Si video_size <= 64 MB: un solo chunk igual a video_size.
    - Si video_size > 64 MB: chunk estándar de 10 MB (o 64 MB si supera 1000 chunks)
      y total_chunk_count = video_size // chunk_size para que el último chunk absorba
      los bytes sobrantes (hasta 128 MB máximo permitido por TikTok).
    """
    if video_size <= 0:
        raise ValueError("El tamaño del video para TikTok debe ser mayor que 0 bytes.")
    if video_size <= MAX_SINGLE_CHUNK_BYTES:
        return video_size, 1

    chunk_size = DEFAULT_CHUNK_BYTES
    total_chunks = video_size // chunk_size
    if total_chunks > MAX_CHUNK_COUNT:
        chunk_size = MAX_SINGLE_CHUNK_BYTES
        total_chunks = video_size // chunk_size
    if total_chunks < 1:
        total_chunks = 1
    return chunk_size, total_chunks


def _extract_tiktok_error(response: requests.Response) -> tuple[str, str | None]:
    try:
        payload = response.json()
    except ValueError:
        text = (response.text or "").strip()
        return f"HTTP {response.status_code}: {text[:250]}", None

    if isinstance(payload, dict):
        err = payload.get("error")
        if isinstance(err, dict):
            code = str(err.get("code") or "")
            msg = str(err.get("message") or "")
            if code and code != "ok":
                return f"HTTP {response.status_code} ({code}): {msg}", code
        if payload.get("error_description") or payload.get("error"):
            code = str(payload.get("error") or "")
            desc = str(payload.get("error_description") or payload.get("message") or "")
            return f"HTTP {response.status_code} ({code}): {desc}", code

    return f"HTTP {response.status_code}: {str(payload)[:250]}", None


class TikTokPublisher:
    """Publica videos en TikTok Content Posting API v2 usando FILE_UPLOAD."""

    def __init__(
        self,
        access_token: str | None = None,
        privacy_level: str = "SELF_ONLY",
        client_key: str | None = None,
        client_secret: str | None = None,
        refresh_token: str | None = None,
        poll_interval: int = 5,
        max_wait_seconds: int = 300,
        session: requests.Session | None = None,
    ) -> None:
        self.access_token = (access_token or "").strip()
        normalized_privacy = (privacy_level or "SELF_ONLY").strip().upper()
        if normalized_privacy not in ALLOWED_PRIVACY_LEVELS:
            raise ValueError(
                f"TIKTOK_PRIVACY_LEVEL inválido '{normalized_privacy}'. "
                f"Permitidos: {', '.join(sorted(ALLOWED_PRIVACY_LEVELS))}."
            )
        self.privacy_level = normalized_privacy
        self.client_key = (client_key or "").strip()
        self.client_secret = (client_secret or "").strip()
        self.refresh_token = (refresh_token or "").strip()
        self.poll_interval = max(1, int(poll_interval))
        self.max_wait_seconds = max(10, int(max_wait_seconds))
        self.session = session or requests.Session()
        self._refresh_rotated = False

    def _can_refresh(self) -> bool:
        return bool(self.client_key and self.client_secret and self.refresh_token)

    def refresh_access_token(self) -> tuple[str, bool]:
        """Refresca el User Access Token de TikTok y detecta rotación de refresh_token."""
        if not self._can_refresh():
            raise TikTokPublishError(
                "No se puede refrescar el token de TikTok: faltan TIKTOK_CLIENT_KEY, "
                "TIKTOK_CLIENT_SECRET o TIKTOK_REFRESH_TOKEN."
            )

        try:
            response = self.session.post(
                f"{TIKTOK_API_BASE}/v2/oauth/token/",
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Cache-Control": "no-cache",
                },
                data={
                    "client_key": self.client_key,
                    "client_secret": self.client_secret,
                    "grant_type": "refresh_token",
                    "refresh_token": self.refresh_token,
                },
                timeout=30,
            )
        except requests.RequestException as exc:
            raise TikTokPublishError(f"Error de red refrescando token TikTok: {exc}") from exc

        if response.status_code >= 400:
            msg, code = _extract_tiktok_error(response)
            raise TikTokPublishError(msg, code=code, status_code=response.status_code)

        payload = response.json()
        new_access_token = str(payload.get("access_token") or "").strip()
        if not new_access_token:
            raise TikTokPublishError(f"TikTok no devolvió access_token al refrescar: {payload}")

        new_refresh_token = str(payload.get("refresh_token") or "").strip()
        rotated = bool(new_refresh_token and new_refresh_token != self.refresh_token)
        if new_refresh_token:
            self.refresh_token = new_refresh_token
        self.access_token = new_access_token
        self._refresh_rotated = self._refresh_rotated or rotated
        return new_access_token, rotated

    def _post_json(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        url = f"{TIKTOK_API_BASE}{path}"
        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Content-Type": "application/json; charset=UTF-8",
        }
        try:
            response = self.session.post(url, headers=headers, json=body, timeout=60)
        except requests.RequestException as exc:
            raise TikTokPublishError(f"Error de red conectando con TikTok: {exc}") from exc

        if response.status_code >= 400:
            msg, code = _extract_tiktok_error(response)
            raise TikTokPublishError(msg, code=code, status_code=response.status_code)

        try:
            payload = response.json()
        except ValueError as exc:
            raise TikTokPublishError(
                f"Respuesta no JSON desde TikTok (HTTP {response.status_code})."
            ) from exc

        if isinstance(payload, dict):
            err = payload.get("error")
            if isinstance(err, dict):
                code = str(err.get("code") or "")
                if code and code != "ok":
                    raise TikTokPublishError(
                        f"TikTok API ({code}): {err.get('message', '')}",
                        code=code,
                        status_code=response.status_code,
                    )
        return payload if isinstance(payload, dict) else {}

    def _init_video_upload(
        self,
        title: str,
        video_size: int,
        chunk_size: int,
        total_chunks: int,
        *,
        draft_inbox: bool = False,
    ) -> tuple[str, str]:
        source_info = {
            "source": "FILE_UPLOAD",
            "video_size": video_size,
            "chunk_size": chunk_size,
            "total_chunk_count": total_chunks,
        }
        if draft_inbox:
            endpoint = "/v2/post/publish/inbox/video/init/"
            body: dict[str, Any] = {"source_info": source_info}
        else:
            endpoint = "/v2/post/publish/video/init/"
            body = {
                "post_info": {
                    "title": (title or "")[:2200],
                    "privacy_level": self.privacy_level,
                    "disable_duet": False,
                    "disable_comment": False,
                    "disable_stitch": False,
                },
                "source_info": source_info,
            }

        try:
            payload = self._post_json(endpoint, body)
        except TikTokPublishError as exc:
            is_auth_err = exc.status_code == 401 or (
                exc.code in {"access_token_invalid", "invalid_token", "token_expired"}
            )
            if is_auth_err and self._can_refresh():
                self.refresh_access_token()
                payload = self._post_json(endpoint, body)
            else:
                raise

        data = payload.get("data") or {}
        publish_id = str(data.get("publish_id") or "")
        upload_url = str(data.get("upload_url") or "")
        if not publish_id or not upload_url:
            raise TikTokPublishError(f"Respuesta init incompleta de TikTok: {payload}")
        return publish_id, upload_url

    def _upload_chunks(
        self,
        upload_url: str,
        video_path: Path,
        video_size: int,
        chunk_size: int,
        total_chunks: int,
    ) -> None:
        with video_path.open("rb") as fh:
            for chunk_index in range(total_chunks):
                start_byte = chunk_index * chunk_size
                if chunk_index == total_chunks - 1:
                    bytes_to_read = video_size - start_byte
                else:
                    bytes_to_read = chunk_size
                end_byte = start_byte + bytes_to_read - 1

                chunk_bytes = fh.read(bytes_to_read)
                if len(chunk_bytes) != bytes_to_read:
                    raise TikTokPublishError(
                        f"Lectura incompleta del chunk {chunk_index + 1}/{total_chunks}."
                    )

                headers = {
                    "Content-Range": f"bytes {start_byte}-{end_byte}/{video_size}",
                    "Content-Length": str(len(chunk_bytes)),
                    "Content-Type": "video/mp4",
                }
                try:
                    response = self.session.put(
                        upload_url,
                        headers=headers,
                        data=chunk_bytes,
                        timeout=300,
                    )
                except requests.RequestException as exc:
                    raise TikTokPublishError(
                        f"Error subiendo chunk {chunk_index + 1}/{total_chunks} a TikTok: {exc}"
                    ) from exc

                if response.status_code >= 400:
                    msg, code = _extract_tiktok_error(response)
                    raise TikTokPublishError(msg, code=code, status_code=response.status_code)

    def _wait_for_publish_complete(self, publish_id: str) -> dict[str, Any]:
        deadline = time.monotonic() + self.max_wait_seconds
        while True:
            payload = self._post_json(
                "/v2/post/publish/status/fetch/",
                {"publish_id": publish_id},
            )
            data = payload.get("data") or {}
            status = str(data.get("status") or "").upper()
            if status in {"PUBLISH_COMPLETE", "SEND_TO_USER_INBOX"}:
                return data
            if status == "FAILED":
                fail_reason = data.get("fail_reason") or "Error desconocido en procesamiento TikTok"
                raise TikTokPublishError(f"TikTok falló al procesar el video: {fail_reason}")

            if time.monotonic() >= deadline:
                raise TikTokPublishError(
                    f"Tiempo de espera agotado ({self.max_wait_seconds}s) esperando estado en TikTok "
                    f"(último estado: {status or 'DESCONOCIDO'})."
                )
            time.sleep(self.poll_interval)

    def publish_video(
        self,
        video_path: Path,
        title: str = "",
        *,
        draft_inbox: bool = False,
    ) -> PublishResult:
        """Sube un video MP4 a TikTok (publicación directa o borrador Inbox vía video.upload)."""
        self._refresh_rotated = False

        if not self.access_token:
            if self._can_refresh():
                try:
                    self.refresh_access_token()
                except Exception as exc:
                    return PublishResult(platform="TikTok", success=False, error=str(exc))
            else:
                return PublishResult(
                    platform="TikTok",
                    success=False,
                    error="Falta configurar TIKTOK_ACCESS_TOKEN.",
                )

        try:
            video_size = video_path.stat().st_size
            chunk_size, total_chunks = calculate_tiktok_chunks(video_size)
            publish_id, upload_url = self._init_video_upload(
                title=title,
                video_size=video_size,
                chunk_size=chunk_size,
                total_chunks=total_chunks,
                draft_inbox=draft_inbox,
            )
            self._upload_chunks(
                upload_url=upload_url,
                video_path=video_path,
                video_size=video_size,
                chunk_size=chunk_size,
                total_chunks=total_chunks,
            )
            status_data = self._wait_for_publish_complete(publish_id)

            post_ids = (
                status_data.get("publicaly_available_post_id")
                or status_data.get("publicly_available_post_id")
                or []
            )
            if draft_inbox:
                url = f"tiktok_inbox:{publish_id}"
            elif isinstance(post_ids, list) and post_ids:
                url = f"https://www.tiktok.com/@/video/{post_ids[0]}"
            else:
                url = f"tiktok_publish_id:{publish_id} ({self.privacy_level})"

            notes = []
            if draft_inbox:
                notes.append("Borrador enviado al Inbox de TikTok (video.upload)")
            elif self.privacy_level == "SELF_ONLY":
                notes.append("Modo SELF_ONLY (privado/borrador listo para hacer público desde el móvil)")
            else:
                notes.append(f"Modo {self.privacy_level}")
            if self._refresh_rotated:
                notes.append(
                    "Aviso: TikTok rotó el refresh_token; actualiza el secret TIKTOK_REFRESH_TOKEN si usas renovación automática."
                )

            return PublishResult(
                platform="TikTok",
                success=True,
                media_id=publish_id,
                url=url,
                note=" | ".join(notes),
            )
        except Exception as exc:
            return PublishResult(
                platform="TikTok",
                success=False,
                error=str(exc),
            )

    def upload_video_draft(self, video_path: Path) -> PublishResult:
        """Sube un video MP4 como borrador al Inbox de TikTok usando el scope video.upload."""
        return self.publish_video(video_path, title="", draft_inbox=True)
