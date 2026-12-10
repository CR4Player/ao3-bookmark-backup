# syntax=docker/dockerfile:1
FROM --platform=$BUILDPLATFORM python:3.12-slim AS font-assets

# 在原生构建机预下载并校验自托管字体（霞鹜文楷、Source Serif 4、JetBrains Mono、MiSans），避免 QEMU 慢速解压
RUN python - <<'EOF'
import base64, hashlib, io, re, tarfile, urllib.request
from pathlib import Path

def fetch_verified(url, expected_sha512):
    data = urllib.request.urlopen(url, timeout=90).read()
    digest = base64.b64encode(hashlib.sha512(data).digest()).decode("ascii")
    assert digest == expected_sha512, f"SHA512 mismatch for {url}: {digest}"
    return data

# 1. 霞鹜文楷（屏显 GB 版）
wk_data = fetch_verified(
    "https://registry.npmjs.org/lxgw-wenkai-screen-webfont/-/lxgw-wenkai-screen-webfont-1.7.0.tgz",
    "xvfF4V26Mb335xKg3uxljz+V2nq4F5ek0ku9pmyKgT0Dzo/d2rHi7WpnqgvM9mlXAcAKOrxrcDmUZiIs/ZQ9bQ==",
)
out = Path("/fonts/wenkai")
files_out = out / "files"
files_out.mkdir(parents=True, exist_ok=True)
count = 0
with tarfile.open(fileobj=io.BytesIO(wk_data), mode="r:gz") as tf:
    for m in tf.getmembers():
        if not m.isfile():
            continue
        if m.name == "package/lxgwwenkaigbscreen.css":
            (out / "style.css").write_bytes(tf.extractfile(m).read())
        elif m.name == "package/OFL.txt":
            (out / "OFL.txt").write_bytes(tf.extractfile(m).read())
        elif m.name.startswith("package/files/lxgwwenkaigbscreen-subset-") and m.name.endswith(".woff2"):
            fname = m.name.rsplit("/", 1)[-1]
            assert re.fullmatch(r"lxgwwenkaigbscreen-subset-\d+\.woff2", fname)
            (files_out / fname).write_bytes(tf.extractfile(m).read())
            count += 1
assert (out / "style.css").is_file() and (out / "style.css").stat().st_size > 10000
assert count == 97, f"Expected 97 woff2 subsets, got {count}"

# 2. Source Serif 4 + JetBrains Mono（纯拉丁子集）
ed_out = Path("/fonts/editorial")
ed_files = ed_out / "files"
ed_files.mkdir(parents=True, exist_ok=True)
ed_css_parts = []

def extract_fontsource(tgz_data, css_names, allowed_file_re):
    with tarfile.open(fileobj=io.BytesIO(tgz_data), mode="r:gz") as tf:
        for css_name in css_names:
            raw_css = tf.extractfile(f"package/{css_name}").read().decode("utf-8")
            for block in re.findall(r"/\*[^*]*latin[^*]*\*/\s*@font-face\s*\{[^}]+\}", raw_css):
                if "cyrillic" in block or "greek" in block or "vietnamese" in block:
                    continue
                cleaned = re.sub(r",\s*url\([^)]+\.woff\)\s*format\('woff'\)", "", block)
                ed_css_parts.append(cleaned)
        for m in tf.getmembers():
            if not m.isfile() or not m.name.startswith("package/files/"):
                continue
            fname = m.name.rsplit("/", 1)[-1]
            if allowed_file_re.fullmatch(fname):
                (ed_files / fname).write_bytes(tf.extractfile(m).read())

ss_data = fetch_verified(
    "https://registry.npmjs.org/@fontsource/source-serif-4/-/source-serif-4-5.3.2.tgz",
    "HA1ODuOAOy/gNDqPIqzFA9R6d0zmqtpHVBnhZzDBfvWVodYSy57CD0V5hHdduZ+67YV6w10tZqJ2ngrUAwuWKQ==",
)
extract_fontsource(
    ss_data,
    ["400.css", "400-italic.css", "600.css", "700.css"],
    re.compile(r"source-serif-4-latin(?:-ext)?-(?:400|600|700)-(?:normal|italic)\.woff2"),
)

jm_data = fetch_verified(
    "https://registry.npmjs.org/@fontsource/jetbrains-mono/-/jetbrains-mono-5.3.1.tgz",
    "3OfoLKmS/+uhTMWUhJRlrzkw/1L0fFQ76nMa6KEa4XooF2vI1h8kFIf2G7LOt9GMiYnXWHBfFKwDjrpjqy/5bQ==",
)
extract_fontsource(
    jm_data,
    ["400.css", "500.css"],
    re.compile(r"jetbrains-mono-latin(?:-ext)?-(?:400|500)-normal\.woff2"),
)
(ed_out / "style.css").write_text("\n\n".join(ed_css_parts) + "\n", encoding="utf-8")
assert len(list(ed_files.glob("*.woff2"))) >= 12

# 3. MiSans（小米兰亭 Regular 分片）
ms_data = fetch_verified(
    "https://registry.npmjs.org/misans/-/misans-5.0.0.tgz",
    "8cNqn0n0f+NCuXFT9VMVcfO2/zPp3DA89AQKGJOVWdTM8qkYW7NT0+qGyn1j3PmXeGAc1sVJY6+unBWz01b1+g==",
)
ms_out = Path("/fonts/misans")
ms_files = ms_out / "files"
ms_files.mkdir(parents=True, exist_ok=True)
ms_count = 0
with tarfile.open(fileobj=io.BytesIO(ms_data), mode="r:gz") as tf:
    for m in tf.getmembers():
        if not m.isfile():
            continue
        if m.name == "package/lib/Normal/MiSans-Regular.min.css":
            css_txt = tf.extractfile(m).read().decode("utf-8")
            css_txt = re.sub(r"url\(['\"]?(MiSans-Regular\.[^)'\"]+\.woff2)['\"]?\)", r"url('files/\1')", css_txt)
            (ms_out / "style.css").write_text(css_txt, encoding="utf-8")
        elif m.name.startswith("package/lib/Normal/MiSans-Regular.") and m.name.endswith(".woff2"):
            fname = m.name.rsplit("/", 1)[-1]
            if re.fullmatch(r"MiSans-Regular\.[0-9a-f]+\.\d+\.woff2", fname):
                (ms_files / fname).write_bytes(tf.extractfile(m).read())
                ms_count += 1
assert (ms_out / "style.css").is_file() and ms_count > 30
EOF

FROM python:3.12-slim

# 容器内时区：RUN_AT 按这个时区解释
ARG TZ=Asia/Shanghai
ENV TZ=${TZ} \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    OUT_DIR=/data

RUN apt-get update \
 && apt-get install -y --no-install-recommends tzdata ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && ln -snf "/usr/share/zoneinfo/${TZ}" /etc/localtime \
 && echo "${TZ}" > /etc/timezone

WORKDIR /app
COPY requirements.txt /app/
RUN pip install --no-cache-dir -r requirements.txt

COPY --from=font-assets /fonts /app/fonts
COPY ao3_backup.py ao3_cli.py ao3_content.py ao3_db.py ao3_diff.py ao3_http.py ao3_legacy.py ao3_repos.py ao3_scheduler.py ao3_scraper.py ao3_store.py ao3_translate.py ao3_web.py ao3_web.css ao3_web.js ao3_reader.js ao3_favicon.svg ao3_favicon.ico ao3_apple_touch_icon.png /app/

# 非 root 运行；/data 是数据挂载点
RUN useradd --create-home --uid 1000 --shell /usr/sbin/nologin ao3 \
 && mkdir -p /data \
 && touch /data/.volume-ready \
 && chown -R ao3:ao3 /app /data
USER ao3

VOLUME ["/data"]

# 最近一次成功运行超过 HEALTHCHECK_MAX_AGE_HOURS（默认 48）小时即判为不健康
HEALTHCHECK --interval=5m --timeout=20s --start-period=2m --retries=3 \
  CMD ["python", "/app/ao3_backup.py", "--healthcheck"]

STOPSIGNAL SIGTERM
ENTRYPOINT ["python", "/app/ao3_backup.py"]
