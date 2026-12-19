"""Publicador para Instagram Reels y Facebook Reels vía Meta Graph API."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests

META_GRAPH_BASE = "https://graph.facebook.com"
META_RUPLOAD_IG_BASE = "https://rupload.facebook.com/ig-api-upload"
TMPFILES_UPLOAD_URL = "https://tmpfiles.org/api/v1/upload"
IG_IN_PROGRESS_RECOVERY_WAIT_SECONDS = 180

logger = logging.getLogger(__name__)


def to_tmpfiles_direct_url(url: str) -> str:
    """Convierte una URL de página de tmpfiles.org a descarga directa HTTPS (/dl/...)."""
    raw = str(url or "").strip()
    if not raw:
        raise MetaPublishError("La URL devuelta por tmpfiles.org está vacía.")
    parts = urlsplit(raw)
    if not parts.netloc:
        raise MetaPublishError(f"URL inválida devuelta por tmpfiles.org: {raw}")
    path = parts.path or "/"
    if not path.startswith("/dl/"):
        path = f"/dl/{path.lstrip('/')}"
    return urlunsplit(("https", parts.netloc, path, parts.query, parts.fragment))


def _is_rupload_processing_failed_400(exc: Exception) -> bool:
    """Detecta el timeout conocido HTTP 400 ProcessingFailedError de rupload.facebook.com."""
    text = str(exc or "")
    return "HTTP 400" in text and (
        "ProcessingFailedError" in text or "Request processing failed" in text
    )


def _sanitize_sensitive_text(text: str, tokens: tuple[str, ...] = ()) -> str:
    """Enmascara tokens de acceso antes de imprimir o guardar respuestas en logs."""
    sanitized = str(text or "")
    for token in tokens:
        if token and token in sanitized:
            sanitized = sanitized.replace(token, "***")
    return sanitized


def _sanitize_url(url: str, tokens: tuple[str, ...] = ()) -> str:
    """Elimina el valor de access_token en query params antes de registrar la URL."""
    safe_url = _sanitize_sensitive_text(url, tokens)
    try:
        parts = urlsplit(safe_url)
        if not parts.query:
            return safe_url
        query_items = [
            (k, "***" if k.lower() == "access_token" else v)
            for k, v in parse_qsl(parts.query, keep_blank_values=True)
        ]
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query_items), parts.fragment))
    except Exception:
        return safe_url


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
    normalized_video_path: Path | None = None


class MetaPublishError(Exception):
    """Error controlado durante una llamada o subida a Meta Graph API."""


def normalize_video_for_instagram(
    input_path: Path,
    output_path: Path | None = None,
) -> Path:
    """Convierte un video con ffmpeg a un MP4 compatible con Instagram Reels."""
    if not input_path.exists() or input_path.stat().st_size <= 0:
        raise MetaPublishError(f"El archivo de video no existe o está vacío: {input_path}")

    created_temp = False
    if output_path is None:
        fd, temp_name = tempfile.mkstemp(
            prefix=f"{input_path.stem}_",
            suffix="_output_ig.mp4",
            dir=str(input_path.parent),
        )
        os.close(fd)
        output_path = Path(temp_name)
        created_temp = True

    cmd = [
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
        str(output_path),
    ]

    def _cleanup_output() -> None:
        try:
            if output_path is not None and output_path.exists():
                output_path.unlink()
        except OSError:
            pass

    original_size = input_path.stat().st_size
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
            timeout=600,
        )
    except FileNotFoundError as exc:
        if created_temp:
            _cleanup_output()
        raise MetaPublishError(
            "No se encontró ffmpeg en el sistema para normalizar el video de Instagram."
        ) from exc
    except subprocess.TimeoutExpired as exc:
        _cleanup_output()
        raise MetaPublishError(
            f"Tiempo de espera agotado ejecutando ffmpeg para {input_path.name}."
        ) from exc

    if proc.returncode != 0:
        _cleanup_output()
        stderr_tail = (proc.stderr or "").strip()[-1000:]
        raise MetaPublishError(
            f"ffmpeg falló (code={proc.returncode}) normalizando {input_path.name}: {stderr_tail}"
        )

    if not output_path.exists() or output_path.stat().st_size <= 0:
        _cleanup_output()
        raise MetaPublishError(
            f"ffmpeg no generó un archivo válido de salida para Instagram: {output_path}"
        )

    normalized_size = output_path.stat().st_size
    print(
        f"[Meta][Instagram] Video normalizado con ffmpeg: {input_path.name} "
        f"({original_size / (1024 * 1024):.2f} MB, {original_size} bytes) -> "
        f"{output_path.name} ({normalized_size / (1024 * 1024):.2f} MB, {normalized_size} bytes)",
        flush=True,
    )
    return output_path


def _parse_json_safe(response: requests.Response) -> Any | None:
    try:
        return response.json()
    except ValueError:
        return None


def _extract_error_details(payload: Any) -> dict[str, Any]:
    """Extrae campos clave de diagnóstico (error_subcode, error_user_msg, debug_info)."""
    details: dict[str, Any] = {}
    if not isinstance(payload, dict):
        return details

    err = payload.get("error")
    if isinstance(err, dict):
        if err.get("code") is not None:
            details["error_code"] = err.get("code")
        if err.get("error_subcode") is not None:
            details["error_subcode"] = err.get("error_subcode")
        if err.get("message"):
            details["error_message"] = err.get("message")
        if err.get("error_user_title"):
            details["error_user_title"] = err.get("error_user_title")
        if err.get("error_user_msg"):
            details["error_user_msg"] = err.get("error_user_msg")
        if err.get("fbtrace_id"):
            details["fbtrace_id"] = err.get("fbtrace_id")

    debug_info = payload.get("debug_info")
    if isinstance(debug_info, dict):
        details["debug_info"] = debug_info

    return details


def _extract_meta_error(
    response: requests.Response,
    *,
    tokens: tuple[str, ...] = (),
) -> str:
    """Extrae un mensaje de error detallado con response.text completo sin exponer tokens."""
    raw_text = _sanitize_sensitive_text((getattr(response, "text", None) or "").strip(), tokens)
    payload = _parse_json_safe(response)

    if isinstance(payload, dict):
        err = payload.get("error")
        if isinstance(err, dict):
            msg = _sanitize_sensitive_text(str(err.get("message") or "Error desconocido en Meta"), tokens)
            code = err.get("code")
            subcode = err.get("error_subcode")
            user_title = err.get("error_user_title")
            user_msg = err.get("error_user_msg")
            fbtrace_id = err.get("fbtrace_id")
            parts = [f"HTTP {response.status_code}"]
            if code is not None:
                parts.append(f"code={code}")
            if subcode is not None:
                parts.append(f"error_subcode={subcode}")
            if fbtrace_id:
                parts.append(f"fbtrace_id={_sanitize_sensitive_text(str(fbtrace_id), tokens)}")
            detail_parts = [msg]
            if user_title:
                detail_parts.append(
                    f"error_user_title={_sanitize_sensitive_text(str(user_title), tokens)}"
                )
            if user_msg:
                detail_parts.append(
                    f"error_user_msg={_sanitize_sensitive_text(str(user_msg), tokens)}"
                )
            summary = f"{' '.join(parts)}: {' | '.join(detail_parts)}"
            return f"{summary} | response.text={raw_text}" if raw_text else summary

        debug_info = payload.get("debug_info")
        if isinstance(debug_info, dict):
            dbg_parts = [f"HTTP {response.status_code}"]
            if debug_info.get("type"):
                dbg_parts.append(f"type={_sanitize_sensitive_text(str(debug_info['type']), tokens)}")
            if "retriable" in debug_info:
                dbg_parts.append(f"retriable={debug_info['retriable']}")
            dbg_msg = _sanitize_sensitive_text(
                str(debug_info.get("message") or "Error de procesamiento en Meta"),
                tokens,
            )
            summary = f"{' '.join(dbg_parts)}: {dbg_msg}"
            return f"{summary} | response.text={raw_text}" if raw_text else summary

        fallback_text = raw_text or _sanitize_sensitive_text(
            json.dumps(payload, ensure_ascii=False),
            tokens,
        )
        return f"HTTP {response.status_code}: {fallback_text}"

    return f"HTTP {response.status_code}: {raw_text}" if raw_text else f"HTTP {response.status_code}"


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
        error_log_path: str | Path | None = None,
    ) -> None:
        self.ig_user_id = (ig_user_id or "").strip()
        self.fb_page_id = (fb_page_id or "").strip()
        self.ig_access_token = (ig_access_token or "").strip()
        self.fb_page_access_token = (fb_page_access_token or "").strip()
        self.api_version = (api_version or "v22.0").strip()
        self.poll_interval = max(1, int(poll_interval))
        self.max_wait_seconds = max(10, int(max_wait_seconds))
        self.session = session or requests.Session()
        self.error_log_path = Path(error_log_path) if error_log_path else None
        self.last_error_response: str | None = None

    def _tokens_tuple(self) -> tuple[str, ...]:
        return tuple(tok for tok in (self.ig_access_token, self.fb_page_access_token) if tok)

    def _log_meta_error(
        self,
        *,
        platform: str,
        step: str,
        url: str,
        status_code: int | None,
        raw_response_text: str,
        error_details: dict[str, Any] | None = None,
    ) -> None:
        tokens = self._tokens_tuple()
        safe_url = _sanitize_url(url, tokens)
        safe_raw = _sanitize_sensitive_text((raw_response_text or "").strip(), tokens)
        self.last_error_response = safe_raw

        details = dict(error_details) if error_details else {}
        if not details and safe_raw:
            try:
                details = _extract_error_details(json.loads(safe_raw))
            except ValueError:
                details = {}

        ts = datetime.now(timezone.utc).isoformat()
        lines = [
            f"[Meta][{platform}][{step}] {ts} | HTTP={status_code} | URL={safe_url}",
        ]
        if "error_code" in details:
            lines.append(f"  error_code={details['error_code']}")
        if "error_subcode" in details:
            lines.append(f"  error_subcode={details['error_subcode']}")
        if "error_user_title" in details:
            lines.append(
                f"  error_user_title={_sanitize_sensitive_text(str(details['error_user_title']), tokens)}"
            )
        if "error_user_msg" in details:
            lines.append(
                f"  error_user_msg={_sanitize_sensitive_text(str(details['error_user_msg']), tokens)}"
            )
        if "fbtrace_id" in details:
            lines.append(
                f"  fbtrace_id={_sanitize_sensitive_text(str(details['fbtrace_id']), tokens)}"
            )
        if "debug_info" in details:
            dbg_json = _sanitize_sensitive_text(
                json.dumps(details["debug_info"], ensure_ascii=False),
                tokens,
            )
            lines.append(f"  debug_info={dbg_json}")
        lines.append(f"  response.text={safe_raw or '<vacío>'}")

        log_block = "\n".join(lines)
        print(log_block, flush=True)
        logger.error(log_block)

        if self.error_log_path is not None:
            try:
                self.error_log_path.parent.mkdir(parents=True, exist_ok=True)
                with self.error_log_path.open("a", encoding="utf-8") as fh:
                    fh.write(log_block + "\n\n")
            except OSError as exc:
                print(
                    f"[Meta][{platform}] Aviso: no se pudo guardar el log en "
                    f"{self.error_log_path}: {exc}",
                    flush=True,
                )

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
        platform: str = "Meta",
        step: str = "graph_request",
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
            safe_exc = _sanitize_sensitive_text(str(exc), self._tokens_tuple())
            raise MetaPublishError(f"Error de red al conectar con Meta: {safe_exc}") from exc

        raw_text = getattr(response, "text", None) or ""
        if response.status_code >= 400:
            self._log_meta_error(
                platform=platform,
                step=step,
                url=url,
                status_code=response.status_code,
                raw_response_text=raw_text,
                error_details=_extract_error_details(_parse_json_safe(response)),
            )
            raise MetaPublishError(
                _extract_meta_error(response, tokens=self._tokens_tuple())
            )

        try:
            payload = response.json()
        except ValueError as exc:
            self._log_meta_error(
                platform=platform,
                step=step,
                url=url,
                status_code=response.status_code,
                raw_response_text=raw_text,
            )
            safe_raw = _sanitize_sensitive_text(raw_text.strip(), self._tokens_tuple())
            raise MetaPublishError(
                f"Respuesta no JSON desde Meta (HTTP {response.status_code}): {safe_raw}"
            ) from exc

        if isinstance(payload, dict) and "error" in payload:
            self._log_meta_error(
                platform=platform,
                step=step,
                url=url,
                status_code=response.status_code,
                raw_response_text=raw_text or json.dumps(payload, ensure_ascii=False),
                error_details=_extract_error_details(payload),
            )
            raise MetaPublishError(
                _extract_meta_error(response, tokens=self._tokens_tuple())
            )
        return payload if isinstance(payload, dict) else {"data": payload}

    def _upload_binary_to_rupload(
        self,
        upload_uri: str,
        video_path: Path,
        access_token: str,
        *,
        platform: str = "Meta",
        step: str = "rupload_binary",
        content_type: str = "application/octet-stream",
    ) -> dict[str, Any]:
        file_size = video_path.stat().st_size
        if file_size <= 0:
            raise MetaPublishError(f"El archivo de video está vacío: {video_path.name}")

        headers = {
            "Authorization": f"OAuth {access_token}",
            "offset": "0",
            "file_size": str(file_size),
            "Content-Type": content_type,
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
            safe_exc = _sanitize_sensitive_text(str(exc), self._tokens_tuple())
            raise MetaPublishError(f"Error subiendo binario a Meta rupload: {safe_exc}") from exc

        raw_text = getattr(response, "text", None) or ""
        payload = _parse_json_safe(response)

        if response.status_code >= 400:
            self._log_meta_error(
                platform=platform,
                step=step,
                url=upload_uri,
                status_code=response.status_code,
                raw_response_text=raw_text,
                error_details=_extract_error_details(payload),
            )
            raise MetaPublishError(
                _extract_meta_error(response, tokens=self._tokens_tuple())
            )

        if isinstance(payload, dict):
            if "error" in payload or "debug_info" in payload or payload.get("success") is False:
                self._log_meta_error(
                    platform=platform,
                    step=step,
                    url=upload_uri,
                    status_code=response.status_code,
                    raw_response_text=raw_text or json.dumps(payload, ensure_ascii=False),
                    error_details=_extract_error_details(payload),
                )
                raise MetaPublishError(
                    _extract_meta_error(response, tokens=self._tokens_tuple())
                )
            return payload
        return {"raw": raw_text}

    def _fetch_ig_container_status(
        self,
        container_id: str,
        token: str,
    ) -> tuple[str | None, str | None]:
        """Consulta el estado del contenedor IG tras un fallo en rupload (best-effort)."""
        url = self._graph_url(container_id)
        try:
            response = self.session.request(
                "GET",
                url,
                params={
                    "fields": "status_code,status",
                    "access_token": token,
                },
                timeout=30,
            )
        except Exception:
            return None, None

        status_code = getattr(response, "status_code", None)
        raw_text = getattr(response, "text", None)
        if not isinstance(status_code, int) or not isinstance(raw_text, str):
            return None, None

        safe_raw = _sanitize_sensitive_text(raw_text.strip(), self._tokens_tuple())
        if not safe_raw:
            return None, None

        payload = _parse_json_safe(response)
        container_status: str | None = None
        if status_code == 200 and isinstance(payload, dict):
            raw_status = str(payload.get("status_code") or "").strip().upper()
            container_status = raw_status or None

        if container_status in {"IN_PROGRESS", "FINISHED"}:
            print(
                f"[Meta][Instagram][ig_rupload_error_container_status] "
                f"HTTP={status_code} | URL={_sanitize_url(url, self._tokens_tuple())} | "
                f"status_code={container_status} | response.text={safe_raw}",
                flush=True,
            )
        else:
            self._log_meta_error(
                platform="Instagram",
                step="ig_rupload_error_container_status",
                url=url,
                status_code=status_code,
                raw_response_text=safe_raw,
                error_details=_extract_error_details(payload),
            )
        return container_status, f"container_status(HTTP {status_code})={safe_raw}"

    def _upload_to_temp_url(self, video_path: Path) -> str:
        """Sube el MP4 normalizado a tmpfiles.org y devuelve el enlace directo HTTPS (/dl/)."""
        file_size = video_path.stat().st_size
        print(
            f"[Meta][Instagram] Subiendo {video_path.name} ({file_size} bytes) a "
            f"{TMPFILES_UPLOAD_URL} para fallback video_url...",
            flush=True,
        )
        try:
            with video_path.open("rb") as fh:
                response = self.session.post(
                    TMPFILES_UPLOAD_URL,
                    files={"file": ("reel.mp4", fh, "video/mp4")},
                    timeout=300,
                )
        except requests.RequestException as exc:
            safe_exc = _sanitize_sensitive_text(str(exc), self._tokens_tuple())
            raise MetaPublishError(f"Error subiendo video temporal a tmpfiles.org: {safe_exc}") from exc

        status_code = getattr(response, "status_code", 0)
        raw_text = getattr(response, "text", None) or ""
        payload = _parse_json_safe(response)

        if status_code >= 400:
            self._log_meta_error(
                platform="Instagram",
                step="ig_tmpfiles_upload",
                url=TMPFILES_UPLOAD_URL,
                status_code=status_code,
                raw_response_text=raw_text,
                error_details=_extract_error_details(payload),
            )
            raise MetaPublishError(
                f"tmpfiles.org respondió HTTP {status_code}: "
                f"{_sanitize_sensitive_text(raw_text.strip(), self._tokens_tuple())}"
            )

        if not isinstance(payload, dict) or str(payload.get("status") or "").lower() != "success":
            self._log_meta_error(
                platform="Instagram",
                step="ig_tmpfiles_upload",
                url=TMPFILES_UPLOAD_URL,
                status_code=status_code,
                raw_response_text=raw_text,
            )
            raise MetaPublishError(
                f"Respuesta inesperada de tmpfiles.org (HTTP {status_code}): "
                f"{_sanitize_sensitive_text(raw_text.strip(), self._tokens_tuple())}"
            )

        data_obj = payload.get("data")
        raw_url = str(data_obj.get("url") or "").strip() if isinstance(data_obj, dict) else ""
        direct_url = to_tmpfiles_direct_url(raw_url)
        print(
            f"[Meta][Instagram] Fallback video_url listo: {direct_url}",
            flush=True,
        )
        return direct_url

    def _publish_instagram_reel_via_video_url(
        self,
        normalized_path: Path,
        caption: str,
    ) -> PublishResult:
        """Publica un Reel en Instagram creando un nuevo contenedor vía video_url asíncrono."""
        direct_video_url = self._upload_to_temp_url(normalized_path)

        init_data = self._request_json(
            "POST",
            self._graph_url(f"{self.ig_user_id}/media"),
            data={
                "media_type": "REELS",
                "video_url": direct_video_url,
                "caption": caption[:2200],
                "share_to_feed": "true",
                "access_token": self.ig_access_token,
            },
            platform="Instagram",
            step="ig_create_container_video_url",
        )
        container_id = str(init_data.get("id") or "")
        if not container_id:
            raise MetaPublishError(
                f"Respuesta inesperada creando contenedor IG (video_url): {init_data}"
            )

        print(
            f"[Meta][Instagram] Contenedor video_url creado: container_id={container_id}, "
            f"video_url={direct_video_url}",
            flush=True,
        )
        self._wait_for_ig_container(container_id, self.ig_access_token)

        publish_data = self._request_json(
            "POST",
            self._graph_url(f"{self.ig_user_id}/media_publish"),
            data={
                "creation_id": container_id,
                "access_token": self.ig_access_token,
            },
            platform="Instagram",
            step="ig_media_publish_video_url",
        )
        media_id = str(publish_data.get("id") or container_id)
        permalink = self._fetch_ig_permalink(media_id, self.ig_access_token)
        return PublishResult(
            platform="Instagram",
            success=True,
            media_id=media_id,
            url=permalink or f"ig_media:{media_id}",
            note="Publicado vía fallback video_url",
        )

    def _wait_for_ig_container(
        self,
        container_id: str,
        token: str,
        *,
        max_wait_seconds: int | None = None,
    ) -> None:
        effective_wait = self.max_wait_seconds if max_wait_seconds is None else max(1, int(max_wait_seconds))
        deadline = time.monotonic() + effective_wait
        url = self._graph_url(container_id)
        while True:
            status_data = self._request_json(
                "GET",
                url,
                params={
                    "fields": "status_code,status",
                    "access_token": token,
                },
                platform="Instagram",
                step="ig_poll_container_status",
            )
            status_code = str(status_data.get("status_code") or "").upper()
            if status_code == "FINISHED":
                return
            if status_code in {"ERROR", "EXPIRED"}:
                raw_status = json.dumps(status_data, ensure_ascii=False)
                self._log_meta_error(
                    platform="Instagram",
                    step="ig_container_processing_failed",
                    url=url,
                    status_code=200,
                    raw_response_text=raw_status,
                    error_details=_extract_error_details(status_data),
                )
                detail = status_data.get("status") or status_code
                raise MetaPublishError(
                    f"El contenedor de Instagram ({container_id}) falló en procesamiento: "
                    f"{detail} | response.text={raw_status}"
                )

            if time.monotonic() >= deadline:
                raise MetaPublishError(
                    f"Tiempo de espera agotado ({effective_wait}s) procesando Reel en Instagram "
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
                platform="Instagram",
                step="ig_fetch_permalink",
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
                platform="Facebook",
                step="fb_fetch_permalink",
            )
            permalink = str(data.get("permalink_url") or "").strip()
            if not permalink:
                return fallback
            if permalink.startswith("/"):
                return f"https://www.facebook.com{permalink}"
            return permalink
        except MetaPublishError:
            return fallback

    def publish_instagram_reel(
        self,
        video_path: Path,
        caption: str,
        *,
        keep_normalized: bool = False,
    ) -> PublishResult:
        """Sube y publica un Reel en Instagram mediante upload_type=resumable (rupload.facebook.com)."""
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

        normalized_path: Path | None = None
        try:
            normalized_path = normalize_video_for_instagram(video_path)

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
                platform="Instagram",
                step="ig_create_container",
            )
            container_id = str(init_data.get("id") or "")
            if not container_id:
                raise MetaPublishError(
                    f"Respuesta inesperada creando contenedor IG: {init_data}"
                )
            upload_uri = str(init_data.get("uri") or "").strip()
            if not upload_uri:
                upload_uri = f"{META_RUPLOAD_IG_BASE}/{self.api_version}/{container_id}"

            file_size = normalized_path.stat().st_size if normalized_path.exists() else 0
            print(
                f"[Meta][Instagram] Resumable upload iniciado: container_id={container_id}, "
                f"archivo={normalized_path.name}, file_size={file_size} bytes, "
                f"upload_uri={_sanitize_url(upload_uri, self._tokens_tuple())}",
                flush=True,
            )

            primary_error = ""
            need_video_url_fallback = False

            try:
                self._upload_binary_to_rupload(
                    upload_uri,
                    normalized_path,
                    self.ig_access_token,
                    platform="Instagram",
                    step="ig_rupload_binary",
                    content_type="application/octet-stream",
                )
            except MetaPublishError as rupload_exc:
                container_status, diagnostic = self._fetch_ig_container_status(
                    container_id,
                    self.ig_access_token,
                )
                primary_error = f"{rupload_exc} | {diagnostic}" if diagnostic else str(rupload_exc)

                if _is_rupload_processing_failed_400(rupload_exc) and container_status in {
                    "IN_PROGRESS",
                    "FINISHED",
                }:
                    if container_status == "IN_PROGRESS":
                        recovery_wait = min(
                            self.max_wait_seconds,
                            IG_IN_PROGRESS_RECOVERY_WAIT_SECONDS,
                        )
                        print(
                            f"[Meta][Instagram] rupload devolvió HTTP 400 ProcessingFailedError, "
                            f"pero el contenedor {container_id} sigue en IN_PROGRESS. "
                            f"Esperando hasta {recovery_wait}s...",
                            flush=True,
                        )
                        try:
                            self._wait_for_ig_container(
                                container_id,
                                self.ig_access_token,
                                max_wait_seconds=recovery_wait,
                            )
                        except MetaPublishError as wait_exc:
                            primary_error = f"{primary_error} | {wait_exc}"
                            need_video_url_fallback = True
                    else:
                        print(
                            f"[Meta][Instagram] rupload devolvió HTTP 400 ProcessingFailedError, "
                            f"pero el contenedor {container_id} ya está en FINISHED. "
                            "Continuando con media_publish...",
                            flush=True,
                        )
                else:
                    need_video_url_fallback = True
            else:
                try:
                    self._wait_for_ig_container(container_id, self.ig_access_token)
                except MetaPublishError as wait_exc:
                    primary_error = str(wait_exc)
                    need_video_url_fallback = True

            if need_video_url_fallback:
                print(
                    f"[Meta][Instagram] Activando fallback automático vía video_url "
                    f"tras fallo en resumable upload ({container_id}).",
                    flush=True,
                )
                try:
                    fallback_res = self._publish_instagram_reel_via_video_url(
                        normalized_path,
                        caption,
                    )
                    if keep_normalized and normalized_path.exists():
                        fallback_res.normalized_video_path = normalized_path
                    return fallback_res
                except Exception as fallback_exc:
                    raise MetaPublishError(
                        f"{primary_error} | Fallback video_url también falló: {fallback_exc}"
                    ) from fallback_exc

            publish_data = self._request_json(
                "POST",
                self._graph_url(f"{self.ig_user_id}/media_publish"),
                data={
                    "creation_id": container_id,
                    "access_token": self.ig_access_token,
                },
                platform="Instagram",
                step="ig_media_publish",
            )
            media_id = str(publish_data.get("id") or container_id)
            permalink = self._fetch_ig_permalink(media_id, self.ig_access_token)
            return PublishResult(
                platform="Instagram",
                success=True,
                media_id=media_id,
                url=permalink or f"ig_media:{media_id}",
                normalized_video_path=(
                    normalized_path if keep_normalized and normalized_path.exists() else None
                ),
            )
        except Exception as exc:
            kept_path = (
                normalized_path
                if keep_normalized and normalized_path is not None and normalized_path.exists()
                else None
            )
            return PublishResult(
                platform="Instagram",
                success=False,
                error=str(exc),
                normalized_video_path=kept_path,
            )
        finally:
            if normalized_path is not None and not keep_normalized:
                try:
                    if normalized_path.exists():
                        normalized_path.unlink()
                except OSError:
                    pass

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
                platform="Facebook",
                step="fb_reel_start",
            )
            video_id = str(start_data.get("video_id") or "")
            upload_url = str(start_data.get("upload_url") or "")
            if not video_id or not upload_url:
                raise MetaPublishError(
                    f"Respuesta inesperada iniciando Reel en Facebook: {start_data}"
                )

            self._upload_binary_to_rupload(
                upload_url,
                video_path,
                self.fb_page_access_token,
                platform="Facebook",
                step="fb_rupload_binary",
                content_type="application/octet-stream",
            )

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
                platform="Facebook",
                step="fb_reel_finish",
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
