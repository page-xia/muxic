"""不用 Gradle 直接打 APK：aapt2 -> javac -> d8 -> zipalign -> apksigner。

用法：python build.py
前置：ANDROID_SDK 指向含 build-tools/34.0.0 与 platforms/android-34 的 SDK 根目录。

注意：d8 8.2.2(build-tools 34) 对 javac 11 生成的匿名内部类会抛
"NullPointerException ... String.length()"，换成 JDK 17 编译即可：
  JAVA_HOME=G:/ai/music/jdk-17.0.21.1+2 python build.py （仍用 -source 8 -target 8）
"""
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SDK = Path(os.environ.get("ANDROID_SDK", r"G:/ai/music/android-sdk/sdk"))
BT = SDK / "build-tools" / "34.0.0"
ANDROID_JAR = SDK / "platforms" / "android-34" / "android.jar"
OUT = ROOT / "build"
JAVA_HOME = os.environ.get("JAVA_HOME", r"C:\Program Files\Java\jdk-11")

KS = ROOT / "keystore.jks"
KS_ALIAS = "music"


def load_env(path):
    """读 .env（KEY=VALUE，忽略注释/空行），不引入额外依赖。"""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


load_env(ROOT.parent / ".env")
KS_PASS = os.environ.get("KS_PASS", "change-me")   # 不要提交真实口令
# 仓库里的域名是占位符；打包时用 .env 里的 MUSIC_HOST 注入，别把它写回源码
HOST = os.environ.get("MUSIC_HOST", "music.example.com")
APK_NAME = os.environ.get("APK_NAME", "muxic.apk")


def run(cmd):
    print("+", " ".join(str(c) for c in cmd)[:220])
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True,
                       encoding="utf-8", errors="replace",
                       env={**os.environ, "JAVA_HOME": JAVA_HOME})
    if r.returncode != 0:
        print(r.stdout[-4000:])
        print(r.stderr[-4000:])
        raise SystemExit(f"failed: {cmd[0]}")


def main():
    for p in (BT, ANDROID_JAR):
        if not p.exists():
            raise SystemExit(f"missing SDK component: {p}")
    if OUT.exists():
        shutil.rmtree(OUT)
    for d in ("res_flat", "gen", "classes", "dex"):
        (OUT / d).mkdir(parents=True)

    # 1) 资源编译
    run([BT / "aapt2.exe", "compile", "--dir", ROOT / "res", "-o", OUT / "res.zip"])
    # 2) 资源链接 + 生成 R.java
    run([BT / "aapt2.exe", "link", "-o", OUT / "base.apk",
         "-I", ANDROID_JAR,
         "--manifest", ROOT / "AndroidManifest.xml",
         "-R", OUT / "res.zip",
         "--java", OUT / "gen",
         "--min-sdk-version", "24",
         "--target-sdk-version", "34",
         "--auto-add-overlay"])

    # 3) 编译 Java（先把 src 复制一份，把占位域名换成真实域名，源码本身保持脱敏）
    src_dir = OUT / "src"
    shutil.copytree(ROOT / "src", src_dir)
    if HOST != "music.example.com":
        for p in src_dir.rglob("*.java"):
            s = p.read_text(encoding="utf-8")
            if "music.example.com" in s:
                p.write_text(s.replace("music.example.com", HOST), encoding="utf-8")
    sources = [str(p) for p in src_dir.rglob("*.java")]
    sources += [str(p) for p in (OUT / "gen").rglob("*.java")]
    run([Path(JAVA_HOME) / "bin" / "javac.exe", "-source", "8", "-target", "8",
         "-bootclasspath", ANDROID_JAR, "-encoding", "UTF-8",
         "-d", OUT / "classes"] + sources)

    # 4) dex
    classes = [str(p) for p in (OUT / "classes").rglob("*.class")]
    run([BT / "d8.bat", "--lib", ANDROID_JAR, "--min-api", "26",
         "--output", OUT / "dex"] + classes)

    # 5) classes.dex 打进 apk
    apk = OUT / "unsigned.apk"
    shutil.copy(OUT / "base.apk", apk)
    with zipfile.ZipFile(apk, "a", zipfile.ZIP_DEFLATED) as z:
        z.write(OUT / "dex" / "classes.dex", "classes.dex")

    # 6) 对齐
    run([BT / "zipalign.exe", "-f", "-p", "4", apk, OUT / "aligned.apk"])

    # 7) 签名（keystore 不存在就生成）
    if not KS.exists():
        run([Path(JAVA_HOME) / "bin" / "keytool.exe", "-genkeypair",
             "-keystore", KS, "-alias", KS_ALIAS, "-keyalg", "RSA",
             "-keysize", "2048", "-validity", "10000",
             "-storepass", KS_PASS, "-keypass", KS_PASS,
             "-dname", "CN=Music Square, OU=Personal, O=Muxic, L=Shanghai, ST=Shanghai, C=CN"])
    final = OUT / APK_NAME
    run([BT / "apksigner.bat", "sign",
         "--ks", KS, "--ks-pass", f"pass:{KS_PASS}", "--key-pass", f"pass:{KS_PASS}",
         "--ks-key-alias", KS_ALIAS, "--min-sdk-version", "24",
         "--out", final, OUT / "aligned.apk"])
    run([BT / "apksigner.bat", "verify", "--print-certs", "-v", final])

    print(f"\nOK -> {final}  ({final.stat().st_size/1024/1024:.1f} MB)")


if __name__ == "__main__":
    sys.exit(main())
