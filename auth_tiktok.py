"""Asistente OAuth 2.0 + PKCE para obtener TIKTOK_ACCESS_TOKEN y TIKTOK_REFRESH_TOKEN en .env."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import secrets
import sys
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import requests
from dotenv import load_dotenv

AUTH_URL_BASE = "https://www.tiktok.com/v2/auth/authorize/"
TOKEN_URL = "https://open.tiktokapis.com/v2/oauth/token/"
DEFAULT_REDIRECT_URI = "https://harold20808.github.io/sauce_autopublish/callback/"
DEFAULT_SCOPES = "user.info.basic,video.upload,video.publish"
PKCE_STATE_FILE = Path(".tiktok_pkce_state.json")


def generate_code_verifier(length: int = 64) -> str:
    """Genera un code_verifier PKCE aleatorio (43-128 caracteres RFC 7636)."""
    if not 43 <= length <= 128:
        raise ValueError("La longitud de code_verifier debe estar entre 43 y 128 caracteres.")
    # token_urlsafe produce caracteres [A-Za-z0-9_-] válidos para PKCE.
    verifier = secrets.token_urlsafe(length)[:length]
    return verifier


def compute_code_challenge(code_verifier: str) -> str:
    """Calcula code_challenge = base64url(sha256(code_verifier)) sin padding '='."""
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def build_authorize_url(
    client_key: str,
    redirect_uri: str = DEFAULT_REDIRECT_URI,
    scopes: str = DEFAULT_SCOPES,
    state: str | None = None,
    code_verifier: str | None = None,
) -> tuple[str, str, str]:
    """Construye la URL OAuth v2 con PKCE y devuelve (url, state, code_verifier)."""
    key = (client_key or "").strip()
    if not key:
        raise ValueError("Falta TIKTOK_CLIENT_KEY en el archivo .env.")

    csrf_state = (state or "").strip() or secrets.token_urlsafe(16)
    verifier = (code_verifier or "").strip() or generate_code_verifier()
    challenge = compute_code_challenge(verifier)

    params = {
        "client_key": key,
        "scope": scopes,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "state": csrf_state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    return f"{AUTH_URL_BASE}?{urlencode(params)}", csrf_state, verifier


def extract_code_from_input(raw_input: str) -> str:
    """Extrae y decodifica el parámetro 'code' desde la URL de redirección o un código directo."""
    cleaned = (raw_input or "").strip()
    if not cleaned:
        raise ValueError("No se ingresó ninguna URL de redirección ni código.")

    if "://" in cleaned or "?" in cleaned or "code=" in cleaned:
        parsed = urlparse(cleaned if "://" in cleaned else f"https://localhost/?{cleaned.lstrip('?')}")
        query = parse_qs(parsed.query, keep_blank_values=False)

        if "error" in query:
            err = query["error"][0]
            desc = query.get("error_description", [""])[0]
            raise ValueError(f"TikTok devolvió un error de autorización: {err} {desc}".strip())

        codes = query.get("code")
        if not codes or not codes[0].strip():
            raise ValueError(
                "No se encontró el parámetro 'code' en la URL pegada. "
                "Asegúrate de copiar la URL completa tras autorizar la app."
            )
        return codes[0].strip()

    return cleaned


def exchange_code_for_tokens(
    client_key: str,
    client_secret: str,
    code: str,
    code_verifier: str,
    redirect_uri: str = DEFAULT_REDIRECT_URI,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """Canjea el authorization code + code_verifier PKCE en /v2/oauth/token/."""
    key = (client_key or "").strip()
    secret = (client_secret or "").strip()
    verifier = (code_verifier or "").strip()
    if not key or not secret:
        raise ValueError("Faltan TIKTOK_CLIENT_KEY y/o TIKTOK_CLIENT_SECRET en .env.")
    if not verifier:
        raise ValueError(
            "Falta code_verifier para PKCE. Genera primero la URL con auth_tiktok.py --print-url."
        )

    http = session or requests.Session()
    response = http.post(
        TOKEN_URL,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Cache-Control": "no-cache",
        },
        data={
            "client_key": key,
            "client_secret": secret,
            "code": code.strip(),
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        },
        timeout=30,
    )

    try:
        payload = response.json()
    except ValueError as exc:
        raise RuntimeError(
            f"Respuesta no JSON desde TikTok (HTTP {response.status_code}): {response.text[:250]}"
        ) from exc

    if response.status_code >= 400 or "access_token" not in payload:
        err_code = payload.get("error") or f"HTTP {response.status_code}"
        err_desc = payload.get("error_description") or payload.get("message") or str(payload)
        raise RuntimeError(f"Error canjeando code en TikTok ({err_code}): {err_desc}")

    return payload


def update_env_vars(env_path: Path, updates: dict[str, str]) -> None:
    """Actualiza o agrega variables puntuales en .env conservando el resto intacto."""
    lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
    remaining = dict(updates)
    new_lines: list[str] = []

    for line in lines:
        replaced = False
        for key, value in list(remaining.items()):
            if re.match(rf"^\s*{re.escape(key)}\s*=", line):
                new_lines.append(f"{key}={value}")
                remaining.pop(key)
                replaced = True
                break
        if not replaced:
            new_lines.append(line)

    for key, value in remaining.items():
        new_lines.append(f"{key}={value}")

    env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")


def _save_pkce_state(state_path: Path, state: str, code_verifier: str) -> None:
    state_path.write_text(
        json.dumps({"state": state, "code_verifier": code_verifier}),
        encoding="utf-8",
    )


def _load_pkce_verifier(state_path: Path) -> str:
    if not state_path.is_file():
        return ""
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        return str(data.get("code_verifier") or "").strip()
    except Exception:
        return ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Genera URL OAuth v2 con PKCE de TikTok y guarda tokens en .env."
    )
    parser.add_argument(
        "--print-url",
        action="store_true",
        help="Imprime solo la URL de autorización OAuth v2 con PKCE y guarda code_verifier temporal.",
    )
    parser.add_argument(
        "--exchange",
        metavar="REDIRECT_URL_OR_CODE",
        help="Canjea la URL de redirección (o code) usando el code_verifier guardado y actualiza .env.",
    )
    parser.add_argument(
        "--code-verifier",
        default="",
        help="Opcional: code_verifier PKCE explícito (si no, se lee de .tiktok_pkce_state.json).",
    )
    parser.add_argument(
        "--env-file",
        default=".env",
        help="Ruta al archivo .env (por defecto: .env).",
    )
    args = parser.parse_args(argv)

    env_path = Path(args.env_file)
    load_dotenv(env_path)

    client_key = (os.getenv("TIKTOK_CLIENT_KEY") or "").strip()
    client_secret = (os.getenv("TIKTOK_CLIENT_SECRET") or "").strip()
    if not client_key or not client_secret:
        print(
            "[TikTok OAuth] Error: Debes definir TIKTOK_CLIENT_KEY y TIKTOK_CLIENT_SECRET en .env.",
            file=sys.stderr,
        )
        return 1

    if not args.exchange:
        auth_url, csrf_state, code_verifier = build_authorize_url(
            client_key=client_key,
            redirect_uri=DEFAULT_REDIRECT_URI,
            scopes=DEFAULT_SCOPES,
        )
        _save_pkce_state(PKCE_STATE_FILE, csrf_state, code_verifier)
        print("1) Abre esta URL de autorización OAuth v2 (con PKCE S256) de TikTok en tu navegador:\n")
        print(auth_url)
        print(
            "\n2) Inicia sesión y autoriza los permisos. Tu navegador redirigirá a "
            f"{DEFAULT_REDIRECT_URI}?code=... (puede mostrar error de conexión local, es normal)."
        )
        if args.print_url:
            return 0
        raw_redirect = input("\n3) Pega aquí la URL completa de redirección: ").strip()
    else:
        raw_redirect = args.exchange
        code_verifier = (args.code_verifier or "").strip() or _load_pkce_verifier(PKCE_STATE_FILE)

    try:
        code = extract_code_from_input(raw_redirect)
        token_data = exchange_code_for_tokens(
            client_key=client_key,
            client_secret=client_secret,
            code=code,
            code_verifier=code_verifier,
            redirect_uri=DEFAULT_REDIRECT_URI,
        )
    except Exception as exc:
        print(f"[TikTok OAuth] Error: {exc}", file=sys.stderr)
        return 1

    access_token = str(token_data.get("access_token") or "").strip()
    refresh_token = str(token_data.get("refresh_token") or "").strip()
    updates = {"TIKTOK_ACCESS_TOKEN": access_token}
    if refresh_token:
        updates["TIKTOK_REFRESH_TOKEN"] = refresh_token

    update_env_vars(env_path, updates)

    try:
        if PKCE_STATE_FILE.exists():
            PKCE_STATE_FILE.unlink()
    except OSError:
        pass

    print("\n[TikTok OAuth] Tokens guardados correctamente en .env:")
    print(f"- TIKTOK_ACCESS_TOKEN: guardado ({len(access_token)} caracteres)")
    if refresh_token:
        print(f"- TIKTOK_REFRESH_TOKEN: guardado ({len(refresh_token)} caracteres)")
    else:
        print("- TIKTOK_REFRESH_TOKEN: no devuelto por TikTok en esta respuesta")
    if token_data.get("open_id"):
        print(f"- open_id: {token_data['open_id']}")
    if token_data.get("scope"):
        print(f"- scope: {token_data['scope']}")
    if token_data.get("expires_in"):
        print(f"- expires_in: {token_data['expires_in']} segundos")
    return 0


if __name__ == "__main__":
    sys.exit(main())
