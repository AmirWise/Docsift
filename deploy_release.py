import json
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

# Get github token from git credential
r = subprocess.run(
    ["git", "credential", "fill"],
    input="protocol=https\nhost=github.com\n\n",
    capture_output=True,
    text=True,
)
creds = dict(line.split("=", 1) for line in r.stdout.strip().splitlines() if "=" in line)
token = creds.get("password")

if not token:
    print("ERROR: Could not get GitHub token from git credentials")
    sys.exit(1)

repo = "AmirWise/Docsift"
tag = "v0.8.1"

body = r"""# Docsift v0.8.1 — Auto-Decoding Engine & Recursive Subfolder Databases

[English](#english) | [فارسی](#fa)

---

<a name="english"></a>
## 🚀 English

**Docsift v0.8.1** adds **automatic multi-layer database decoding** inside the native **Rust core** (`docsift_core` v0.8.1) and **full recursive subfolder discovery** (plus built-in `.xlsx`, `.sqlite`/`.db`, and `.gz` DB container loading):

### ⚡ What's New in v0.8.1

- **Automatic Decoding of Encoded / Corrupted Databases**:
  - **Mojibake Auto-Repair**: Fixes double-encoded UTF-8 (`ØªÙ‡Ø±Ø§Ù†` Latin1/Win-1252 and Iranian Win-1256 `طھظ‡ط±ط§ظ†`) transparently across table browsing, Block-Bloom indexing, search, and export
  - **UTF-16LE / UTF-16BE Auto-Transcoding**: Streaming Rust converter creates fast UTF-8 mirrors cached by size & mtime
  - **Escapes, Hex & Base64**: Automatically decodes `\uXXXX` escapes, UTF-8 `%D8%...` URL strings, HTML entities (`&#1578;`), `0x...` hex blobs, and UTF-8/Win-1256 Base64 payloads with zero false positives on normal IDs/passwords/hashes, plus right-click **Save Decoded UTF-8 Copy…**
  - Fixed trailing incomplete UTF-8 byte boundary splits in `detect_format`
- **Recursive Nested Folder Support + Excel / SQLite / GZip DBs**:
  - Selecting a root folder recursively collects **all nested subfolders** off the UI thread (`collect_bigdata_files`), displaying `subfolder/file` hierarchy labels cleanly
  - Zero-dependency extractors for **`.xlsx`**, **`.db` / `.sqlite` / `.sqlite3`**, and **`.gz`** compressed DBs alongside CSV/TSV/JSONL/Log/SQL

### 📦 Downloads for Windows (64-bit)

| File | Type | Description |
|---|---|---|
| **`Docsift-0.8.1-Setup.exe`** | **Installer (Recommended)** | Standard Windows wizard installer with Desktop shortcut and uninstaller |
| **`Docsift-0.8.1-portable.zip`** | **Portable** | Standalone zero-install archive. Extract and run `Docsift.exe` |

---

<a name="fa"></a>
## 🇮🇷 فارسی

نسخه **Docsift v0.8.1** دو قابلیت مهم را به هسته بومی Rust و بخش دیتابیس‌های حجیم اضافه کرده است: **دیکد خودکار دیتابیس‌های اینکدشده و ناخوانا** و **بارگذاری کامل فولدرهای تودرتو (زیرپوشه‌ها)**.

### ✨ ویژگی‌های جدید نسخه 0.8.1

- **دیکد خودکار دیتابیس‌های اینکدشده و به‌هم‌ریخته**:
  - تعمیر خودکار **Mojibake** (`ØªÙ‡Ø±Ø§Ù†` و `طھظ‡ط±ط§ظ†`) در جدول، ایندکس Bloom و جستجو
  - تشخیص و تبدیل خودکار فایل‌های **UTF-16LE / UTF-16BE** و **Windows-1256**
  - دیکد خودکار **Base64**، **Hex (`0x...`)**، **`\uXXXX`**، **URL (`%D8%...`)** و **HTML Entities** بدون تداخل با رمزها یا کدهای عادی + امکان ذخیره خروجی تمیز **UTF-8** با کلیک راست
- **پشتیبانی کامل از فولدرهای تودرتو + اکسل، SQLite و GZip**:
  - با باز کردن پوشه اصلی، تمام دیتابیس‌های داخل **تمام زیرفولدرها** به‌صورت خودکار و با نمایش مسیر زیرفولدر بارگذاری می‌شوند
  - پشتیبانی داخلی از فایل‌های **`.xlsx`**، **`.db` / `.sqlite`** و **`.gz`** در کنار CSV/TSV/JSONL/Log/SQL

### 📦 فایل‌های دانلودی ویندوز (۶۴ بیتی)

- **`Docsift-0.8.1-Setup.exe` (پیشنهادی):** فایل نصب‌کننده استاندارد ویندوز.
- **`Docsift-0.8.1-portable.zip`:** نسخه پرتابل و بدون نیاز به نصب.
"""


def create_or_update_release():
    url = f"https://api.github.com/repos/{repo}/releases"
    payload = {
        "tag_name": tag,
        "target_commitish": "main",
        "name": "Docsift v0.8.1 — Auto-Decoding Engine & Recursive Subfolder Databases",
        "body": body,
        "draft": False,
        "prerelease": False,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"token {token}",
            "User-Agent": "Docsift-Deployer",
            "Accept": "application/vnd.github.v3+json",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req) as resp:
            data = json.loads(resp.read().decode())
            print(f"Created release: {data['html_url']}")
            return data["id"], data["upload_url"].split("{")[0], data.get("assets", [])
    except urllib.error.HTTPError as e:
        if e.code == 422:
            print("Release already exists, fetching existing...")
            req_get = urllib.request.Request(
                f"https://api.github.com/repos/{repo}/releases/tags/{tag}",
                headers={
                    "Authorization": f"token {token}",
                    "User-Agent": "Docsift-Deployer",
                    "Accept": "application/vnd.github.v3+json",
                },
            )
            with urllib.request.urlopen(req_get) as resp_get:
                data = json.loads(resp_get.read().decode())
                req_patch = urllib.request.Request(
                    f"https://api.github.com/repos/{repo}/releases/{data['id']}",
                    data=json.dumps(payload).encode("utf-8"),
                    method="PATCH",
                    headers={
                        "Authorization": f"token {token}",
                        "User-Agent": "Docsift-Deployer",
                        "Accept": "application/vnd.github.v3+json",
                        "Content-Type": "application/json",
                    },
                )
                with urllib.request.urlopen(req_patch) as resp_patch:
                    updated = json.loads(resp_patch.read().decode())
                    return updated["id"], updated["upload_url"].split("{")[0], updated.get("assets", [])
        print("HTTP error:", e.code, e.read().decode())
        raise


def delete_existing_asset(asset_id: int, name: str):
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/releases/assets/{asset_id}",
        method="DELETE",
        headers={
            "Authorization": f"token {token}",
            "User-Agent": "Docsift-Deployer",
            "Accept": "application/vnd.github.v3+json",
        },
    )
    with urllib.request.urlopen(req):
        print(f"Deleted old asset: {name}")


def upload_asset(rel_id: int, file_path: str, content_type: str, existing_assets: list):
    import http.client
    import ssl

    p = Path(file_path)
    file_size = p.stat().st_size
    filename = p.name

    for asset in existing_assets:
        if asset.get("name") == filename:
            delete_existing_asset(asset["id"], filename)

    print(f"Uploading {filename} ({file_size / (1024*1024):.2f} MB)...")

    ctx = ssl.create_default_context()
    conn = http.client.HTTPSConnection("uploads.github.com", timeout=600, context=ctx)
    path = f"/repos/{repo}/releases/{rel_id}/assets?name={filename}"

    conn.connect()
    conn.putrequest("POST", path)
    conn.putheader("Authorization", f"token {token}")
    conn.putheader("User-Agent", "Docsift-Deployer")
    conn.putheader("Accept", "application/vnd.github.v3+json")
    conn.putheader("Content-Type", content_type)
    conn.putheader("Content-Length", str(file_size))
    conn.endheaders()

    chunk_size = 1024 * 1024
    uploaded = 0
    with open(p, "rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            conn.send(chunk)
            uploaded += len(chunk)
            pct = uploaded / file_size * 100
            print(f"\r  {pct:.1f}%", end="", flush=True)

    print()
    response = conn.getresponse()
    res = json.loads(response.read().decode())
    conn.close()
    print(f"Uploaded {filename}: {res.get('browser_download_url')}")


if __name__ == "__main__":
    rel_id, _upload_base, assets = create_or_update_release()
    upload_asset(
        rel_id,
        "dist_installer/Docsift-0.8.1-Setup.exe",
        "application/vnd.microsoft.portable-executable",
        assets,
    )
    upload_asset(
        rel_id,
        "dist_installer/Docsift-0.8.1-portable.zip",
        "application/zip",
        assets,
    )
    print("ALL DONE!")
