# El Refugio del Sauce — Autopublish en la Nube

Sistema de publicación automática a costo **$0** ejecutado con **GitHub Actions** todos los días a las **18:00 hora Perú (`America/Lima`)**, diseñado exclusivamente para el proyecto creativo **El Refugio del Sauce** (`Lyra/Sauce` en Google Drive).

## ¿Qué hace este sistema?

1. **Lee Google Drive directamente desde tus subcarpetas de videos terminados**:
   - Parte del ID de tu carpeta raíz `Lyra` (`LYRA_ROOT_FOLDER_ID`) o de la carpeta directa de videos terminados (`SAUCE_VIDEOS_FOLDER_ID`).
   - Escanea todas las subcarpetas con el formato `"- TEMA - NUMERO MES_3_LETRAS"` (ejemplo: `"- RELOJ - 8 DIC"`) que terminen con la abreviatura de 3 letras del mes actual (`ENE`, `FEB`, `MAR`, `ABR`, `MAY`, `JUN`, `JUL`, `AGO`, `SEP`, `OCT`, `NOV`, `DIC`) y extrae los archivos `.mp4` que estén adentro.
2. **Sincroniza el Google Sheet de control dentro de `Lyra/Sauce`**:
   - Si defines `SAUCE_SHEET_ID`, lo usa directamente.
   - Si no lo defines, busca un Google Sheet existente dentro de `Lyra/Sauce`.
   - Si no existe ninguno, crea uno automáticamente con las columnas exactas:
     `Fecha_Programada`, `Titulo`, `Archivo_MP4`, `Copy_Descripcion`, `Hashtags`, `Tema_Pilar`, `Tipo_Gancho`, `Estado_IG`, `Estado_FB`, `Estado_TikTok`, `URL_Publicacion`, `Notas_Error`.
   - **Sin duplicados**: solo publica en las plataformas cuyo estado sea `Pendiente` y actualiza cada plataforma en el Sheet inmediatamente al terminar (`Publicado` + URL o detalle en `Notas_Error`).
   - **Archivado automático en Drive**: cuando el video queda marcado como `Publicado` en todas las redes activas, mueve automáticamente el archivo `.mp4` hacia la carpeta hermana `PUBLICADOS` (resuelta mediante `SAUCE_PUBLISHED_FOLDER_ID` o detectada dentro de la carpeta padre `CONTENIDO`).
3. **Publica en 3 plataformas**:
   - **Instagram Reels** (Meta Graph API, subida binaria `resumable`).
   - **Facebook Reels** (Meta Graph API en la Página vinculada, flujo de 3 fases `start` -> `rupload` -> `finish`).
   - **TikTok** (TikTok Content Posting API v2 por `FILE_UPLOAD` en chunks, compatible con modo `SELF_ONLY` para Sandbox/borrador privado en 1 toque o `PUBLIC_TO_EVERYONE`).
4. **Notifica por Telegram** al finalizar cada ejecución con el detalle de videos publicados, links y posibles errores.

---

## Estructura del Proyecto

```text
Sauce_Autopublish/
├── .github/
│   └── workflows/
│       └── autopublish.yml      # Cron diario 18:00 Perú (0 23 * * * UTC) + ejecución manual
├── src/
│   ├── __init__.py
│   ├── drive_sheets.py          # Lectura de Drive, parsing de fechas y control en Google Sheets
│   ├── meta_publisher.py        # Publicación en Instagram Reels y Facebook Reels
│   ├── tiktok_publisher.py      # Publicación por chunks en TikTok API v2
│   └── notifier.py              # Resumen HTML por Telegram
├── tests/
│   └── test_autopublish.py      # Pruebas unitarias con mocks
├── main.py                      # Orquestador principal
├── requirements.txt
├── .env.example
└── .gitignore
```

---

## Guía Paso a Paso de Configuración

### Paso 1: Google Drive y Google Sheets (Service Account)

1. Entra a [Google Cloud Console](https://console.cloud.google.com/), crea o selecciona un proyecto.
2. Habilita estas dos APIs en **APIs y servicios -> Biblioteca**:
   - **Google Drive API**
   - **Google Sheets API**
3. Ve a **APIs y servicios -> Credenciales -> Crear credenciales -> Cuenta de servicio**.
4. Crea la cuenta, entra en la pestaña **Claves -> Agregar clave -> Crear clave nueva -> JSON** y descarga el archivo `.json`.
5. Abre tu carpeta raíz **Lyra** en Google Drive:
   - Copia el **ID de la carpeta** desde la URL (`https://drive.google.com/drive/folders/<ESTE_ES_EL_ID>`). Ese es tu `LYRA_ROOT_FOLDER_ID`.
   - Haz clic en **Compartir** sobre la carpeta **Lyra** y agrega el correo `client_email` de la Service Account con permiso de **Editor** (esto permite leer los `.mp4`, leer/actualizar el Sheet y auto-crear el Sheet si aún no existe).
6. *(Opcional)* Si ya tienes un Google Sheet dentro de `Lyra/Sauce`, copia su ID desde la URL (`https://docs.google.com/spreadsheets/d/<ID>/edit`) para `SAUCE_SHEET_ID`. Si no, déjalo vacío y el script lo detectará o creará por ti.

> **Importante:** Asegúrate de que tus subcarpetas dentro de `SAUCE_VIDEOS_FOLDER_ID` (o `Lyra/Sauce`) sigan el formato `"- TEMA - NUMERO MES_3_LETRAS"`, por ejemplo `"- RELOJ - 8 DIC"`, conteniendo el archivo `.mp4` adentro, y que la fila correspondiente del Sheet tenga `Pendiente` en `Estado_IG`, `Estado_FB` y `Estado_TikTok`.

---

### Paso 2: Meta Graph API (Instagram Reels y Facebook Reels)

1. Ve a [Meta for Developers](https://developers.facebook.com/) y crea o abre tu App tipo **Business**.
2. Agrega el producto **Instagram** / **Facebook Login for Business** y verifica tener permisos:
   - `instagram_basic`
   - `instagram_content_publish`
   - `pages_show_list`
   - `pages_read_engagement`
   - `pages_manage_posts`
3. Obtén:
   - **`FB_PAGE_ID`**: ID numérico de tu Página de Facebook vinculada.
   - **`IG_USER_ID`**: ID de tu cuenta profesional de Instagram vinculada a esa Página (`GET /{FB_PAGE_ID}?fields=instagram_business_account`).
   - **`META_ACCESS_TOKEN`**: Token de larga duración (o Page Access Token permanente) con permisos sobre ambos. Si usas tokens distintos para IG y FB, también puedes usar `IG_ACCESS_TOKEN` y `FB_PAGE_ACCESS_TOKEN`.

---

### Paso 3: TikTok Content Posting API v2

1. Entra a [TikTok for Developers](https://developers.tiktok.com/), crea una App y activa el producto **Content Posting API** con el alcance **`video.publish`**.
2. Autoriza tu cuenta de TikTok mediante OAuth 2.0 para obtener tu **`TIKTOK_ACCESS_TOKEN`** (y opcionalmente **`TIKTOK_REFRESH_TOKEN`**, junto con **`TIKTOK_CLIENT_KEY`** y **`TIKTOK_CLIENT_SECRET`** para renovación automática).
3. Configura **`TIKTOK_PRIVACY_LEVEL`**:
   - Si tu app todavía está en **Sandbox / sin auditar**, usa **`SELF_ONLY`**. TikTok subirá el video como privado/borrador en tu cuenta para que lo revises y lo hagas público en 1 toque desde el móvil.
   - Cuando tu app esté auditada y aprobada para publicación directa, cámbialo a **`PUBLIC_TO_EVERYONE`**.

---

### Paso 4: Bot de Telegram

1. Habla con [@BotFather](https://t.me/BotFather) en Telegram, envía `/newbot` y copia el token (`TELEGRAM_BOT_TOKEN`).
2. Envía un mensaje a tu nuevo bot y luego abre en el navegador:
   `https://api.telegram.org/bot<TU_TOKEN>/getUpdates`
   para copiar tu `chat.id` (`TELEGRAM_CHAT_ID`).

---

### Paso 5: Cargar los Secrets en GitHub

1. Sube este repositorio a **GitHub** (puede ser un repositorio **privado**, gratuito con GitHub Actions).
2. En tu repositorio de GitHub ve a:
   **Settings -> Secrets and variables -> Actions -> Secrets -> New repository secret**.
3. Carga cada secreto de la tabla siguiente:

| Secret | Obligatorio | Descripción |
| :--- | :---: | :--- |
| `LYRA_ROOT_FOLDER_ID` | Sí | ID de la carpeta `Lyra` en Google Drive |
| `GOOGLE_CREDENTIALS_JSON` | Sí | Contenido completo del archivo `.json` de la Service Account |
| `SAUCE_SHEET_ID` | No | ID del Google Sheet de control (si se omite, lo busca o crea en `Lyra/Sauce`) |
| `SAUCE_VIDEOS_FOLDER_ID` | No | ID de la carpeta de videos terminados dentro de `Lyra` (sin subcarpetas mensuales) |
| `SAUCE_PUBLISHED_FOLDER_ID` | No | ID de la carpeta `PUBLICADOS` destino (si se omite, busca la carpeta hermana `PUBLICADOS` dentro de `CONTENIDO`) |
| `META_ACCESS_TOKEN` | Sí* | Token de Meta Graph API (*o usa `IG_ACCESS_TOKEN` + `FB_PAGE_ACCESS_TOKEN`) |
| `IG_USER_ID` | Sí | ID de cuenta profesional de Instagram |
| `FB_PAGE_ID` | Sí | ID de la Página de Facebook |
| `IG_ACCESS_TOKEN` | No | Token específico para Instagram (sobrescribe `META_ACCESS_TOKEN`) |
| `FB_PAGE_ACCESS_TOKEN` | No | Token específico de Página FB (sobrescribe `META_ACCESS_TOKEN`) |
| `TIKTOK_ACCESS_TOKEN` | Sí* | Access Token OAuth v2 de TikTok (*o `TIKTOK_REFRESH_TOKEN` + client keys) |
| `TIKTOK_PRIVACY_LEVEL` | No | `SELF_ONLY` (default) o `PUBLIC_TO_EVERYONE` |
| `TIKTOK_CLIENT_KEY` | No | Client Key de TikTok para auto-refresh |
| `TIKTOK_CLIENT_SECRET` | No | Client Secret de TikTok para auto-refresh |
| `TIKTOK_REFRESH_TOKEN` | No | Refresh Token de TikTok para auto-refresh |
| `TELEGRAM_BOT_TOKEN` | Sí | Token del bot de Telegram |
| `TELEGRAM_CHAT_ID` | Sí | ID del chat o grupo de Telegram |

> **Nota sobre `GOOGLE_CREDENTIALS_JSON`:** Pega el contenido completo del archivo `.json` tal cual lo descargaste de Google Cloud. GitHub Actions lo ocultará automáticamente en los logs.

---

## Pruebas Manuales en GitHub Actions y en Local

### Desde GitHub (sin encender tu PC)
1. Ve a la pestaña **Actions** de tu repositorio en GitHub.
2. Selecciona **El Refugio del Sauce - Autopublish**.
3. Haz clic en **Run workflow**:
   - Activa **`dry_run = true`** para probar la conexión con Google Drive, el Google Sheet y Telegram sin publicar todavía en redes ni cambiar estados.
   - Puedes indicar **`target_date`** (ej. `2026-12-08`) para probar un día específico.
4. Una vez validado, el cron **`0 23 * * *`** ejecutará el flujo automáticamente todos los días a las **18:00 hora de Perú**.

### En local (opcional)
```bash
python -m venv .venv
# En Windows PowerShell: .venv\Scripts\Activate.ps1
# En Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Edita .env con tus credenciales (usa DRY_RUN=true para probar primero)
python main.py
```

### Ejecutar pruebas unitarias
```bash
python -m unittest discover -s tests -v
```
