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
tag = "v0.8.2"

body = r"""# Docsift v0.8.2 — Native Rust SQL Server (`.mdf`) Engine

[English](#english) | [فارسی](#fa)

---

<a name="english"></a>
## 🚀 English

**Docsift v0.8.2** introduces a **100% native, zero-dependency Rust Microsoft SQL Server (`.mdf`) page & record engine** (`mdf.rs`) alongside v0.8.1's recursive folder walker and automatic multi-encoding decoder:

### ⚡ What's New in v0.8.2

- **Open 10+ GB SQL Server `.mdf` Databases Natively (No SQL Server Needed!)**:
  - Reads Boot page, `sysallocunits`, `sysrowsets`, `sysschobjs`, `syscolpars`, `sysrscols`, IAM extent bitmaps, and 8 KB FixedVar data pages natively in Rust with zero temporary disk duplication
  - Tested on real 7.08 GB & 10.07 GB `.mdf` files: **475 tables opened in 31.0 ms** (`.mdfcat` cached reopen in **10.92 ms**) and **parallel SWAR search across all 475 tables in 16.5 ms**
  - Decodes `nvarchar`/`nchar` UTF-16LE, `varchar`/`char` Windows-1256/UTF-8, `int`/`bigint`/`decimal`/`money`/`bit`/`date`/`datetime`/`uniqueidentifier`, and exports any table cleanly to UTF-8 CSV
  - Added a live **Filter tables / files…** box in the Big Data sidebar and `.mdf` discovery inside folder imports

### 📦 Downloads for Windows (64-bit)

| File | Type | Description |
|---|---|---|
| **`Docsift-0.8.2-Setup.exe`** | **Installer (Recommended)** | Standard Windows wizard installer with Desktop shortcut and uninstaller |
| **`Docsift-0.8.2-portable.zip`** | **Portable** | Standalone zero-install archive. Extract and run `Docsift.exe` |

---

<a name="fa"></a>
## 🇮🇷 فارسی

نسخه **Docsift v0.8.2** موتور تمام‌بومی و بدون وابستگی **Microsoft SQL Server (`.mdf`)** را در هسته **Rust** (`mdf.rs`) اضافه کرده است تا فایل‌های باینری سنگین `.mdf` مستقیماً بدون نیاز به نصب SQL Server باز، دیکد و جستجو شوند.

### ✨ ویژگی‌های جدید نسخه 0.8.2

- **پشتیبانی بومی از دیتابیس‌های SQL Server `.mdf` در Rust**:
  - شناسایی خودکار فایل‌های `.mdf` در انتخاب فایل و پوشه، خواندن صفحات ۸ کیلوبایتی، جدول‌های سیستمی و IAM بدون کپی فایل موقت حجیم روی دیسک
  - تست‌شده روی فایل‌های ۷.۰۸ و ۱۰.۰۷ گیگابایتی: **باز کردن ۴۷۵ جدول در ۳۱ میلی‌ثانیه** (بارگذاری مجدد کش در **۱۰.۹ میلی‌ثانیه**) و جستجوی همزمان در **۱۶.۵ میلی‌ثانیه**
  - دیکد کامل ستون‌های فارسی `nvarchar` (UTF-16)، `varchar` (Win-1256)، اعداد، تاریخ‌ها و خروجی UTF-8 + کادر فیلتر سریع جدول‌ها و فایل‌ها

### 📦 فایل‌های دانلودی ویندوز (۶۴ بیتی)

- **`Docsift-0.8.2-Setup.exe` (پیشنهادی):** فایل نصب‌کننده استاندارد ویندوز.
- **`Docsift-0.8.2-portable.zip`:** نسخه پرتابل و بدون نیاز به نصب.
"""


def create_or_update_release():
    url = f"https://api.github.com/repos/{repo}/releases"
    payload = {
        "tag_name": tag,
        "target_commitish": "main",
        "name": "Docsift v0.8.2 — Native Rust SQL Server (.mdf) Engine",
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
        "dist_installer/Docsift-0.8.2-Setup.exe",
        "application/vnd.microsoft.portable-executable",
        assets,
    )
    upload_asset(
        rel_id,
        "dist_installer/Docsift-0.8.2-portable.zip",
        "application/zip",
        assets,
    )
    print("ALL DONE!")
