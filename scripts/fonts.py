"""Install optional webfonts or build a single Chinese WOFF2 subset."""

import argparse
from pathlib import Path
from shutil import copyfileobj
import sys
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
GEIST = "https://github.com/vercel/geist-font/raw/main/packages/next/dist/fonts"
NOTO = "https://github.com/notofonts/noto-cjk/raw/main"
DIRECT = {
    "Geist-Regular.woff2": f"{GEIST}/geist-sans/Geist-Regular.woff2",
    "Geist-Medium.woff2": f"{GEIST}/geist-sans/Geist-Medium.woff2",
    "Geist-SemiBold.woff2": f"{GEIST}/geist-sans/Geist-SemiBold.woff2",
    "GeistMono-Regular.woff2": f"{GEIST}/geist-mono/GeistMono-Regular.woff2",
}
ARCHIVES = {
    "Satoshi-Variable.woff2": (
        "https://api.fontshare.com/v2/fonts/download/satoshi", "Satoshi-Variable.woff2",
    ),
    "SmileySans-Oblique.woff2": (
        "https://github.com/atelier-anchor/smiley-sans/releases/download/v2.0.1/smiley-sans-v2.0.1.zip",
        "SmileySans-Oblique.ttf.woff2",
    ),
}
SUBSETS = {
    "LXGWWenKai.subset.woff2": "https://github.com/lxgw/LxgwWenKai/releases/download/v1.520/LXGWWenKai-Regular.ttf",
    "NotoSansSC-Regular.subset.woff2": f"{NOTO}/Sans/SubsetOTF/SC/NotoSansSC-Regular.otf",
    "NotoSerifSC-Regular.subset.woff2": f"{NOTO}/Serif/SubsetOTF/SC/NotoSerifSC-Regular.otf",
    "MiSans-Regular.subset.woff2": (
        "https://github.com/woods-marshes/chat-multiplatform/raw/main/core/ui/src/commonMain/"
        "composeResources/font/MiSans-Regular.ttf"
    ),
}


def characters(source):
    if not source.is_dir():
        raise ValueError(f"找不到源码目录 {source}")
    chars = set("，。、；：？！“”‘’（）《》【】—…·　0123456789")
    extensions = {".html", ".htm", ".vue", ".jsx", ".tsx", ".js", ".ts", ".md", ".json", ".txt", ".css"}
    for path in source.rglob("*"):
        if path.is_file() and path.suffix.lower() in extensions:
            chars.update(ch for ch in path.read_text(encoding="utf-8", errors="ignore") if ord(ch) > 0x2000)
    return "".join(sorted(chars))


def valid_font(path):
    from fontTools.ttLib import TTFont

    if not path.is_file():
        return False
    try:
        with TTFont(path) as font:
            return font.flavor == "woff2" and bool(font.getBestCmap())
    except Exception:
        return False


def subset(source, text, output):
    from fontTools.subset import main

    main([str(source), f"--text={text}", f"--output-file={output}", "--flavor=woff2",
          "--layout-features=*", "--no-hinting", "--desubroutinize"])


def replace_font(candidate, target):
    if not valid_font(candidate):
        raise ValueError("文件不是可用的 WOFF2 字体")
    candidate.replace(target)
    print(f"已生成 {target.name}")


def download(url, path):
    with urlopen(url, timeout=120) as response, path.open("wb") as output:
        copyfileobj(response, output)


def install(root):
    public = root / "public" / "fonts"
    public.mkdir(parents=True, exist_ok=True)
    text = characters(root / "src")
    failed = []
    for name in [*DIRECT, *ARCHIVES, *SUBSETS]:
        target = public / name
        # Regenerate subsets on every run so new UI copy gets glyphs.
        if name not in SUBSETS and valid_font(target):
            print(f"已安装 {name}")
            continue
        try:
            with TemporaryDirectory(dir=root) as temp:
                candidate = Path(temp) / name
                if name in DIRECT:
                    download(DIRECT[name], candidate)
                elif name in ARCHIVES:
                    url, filename = ARCHIVES[name]
                    bundle = Path(temp) / "source.zip"
                    download(url, bundle)
                    with ZipFile(bundle) as archive:
                        # Only read the named font. Do not extract arbitrary archive paths.
                        matches = [p for p in archive.namelist() if Path(p).name.lower() == filename.lower()]
                        if len(matches) != 1:
                            raise ValueError(f"压缩包中未找到唯一的 {filename}")
                        with archive.open(matches[0]) as font, candidate.open("wb") as out:
                            copyfileobj(font, out)
                else:
                    source = Path(temp) / "source"
                    download(SUBSETS[name], source)
                    subset(source, text, candidate)
                replace_font(candidate, target)
        except Exception as error:
            failed.append(name)
            print(f"{name} 未更新，{error}", file=sys.stderr)
    return failed


def main():
    parser = argparse.ArgumentParser(description="安装番茄钟可选字体，或单独生成中文子集")
    commands = parser.add_subparsers(dest="command")
    single = commands.add_parser("subset")
    single.add_argument("font", type=Path)
    single.add_argument("source", type=Path)
    single.add_argument("output", type=Path, nargs="?")
    args = parser.parse_args()
    try:
        import brotli
        import fontTools.subset
    except ImportError:
        parser.error("请使用当前 Python 安装依赖，运行 python -m pip install fonttools brotli")
    if args.command == "subset":
        output = args.output or Path("fonts/dist") / f"{args.font.stem}.subset.woff2"
        output.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=output.parent) as temp:
            candidate = Path(temp) / output.name
            subset(args.font, characters(args.source), candidate)
            replace_font(candidate, output)
        return 0
    failed = install(ROOT)
    if failed:
        print(f"{len(failed)} 个字体未更新。可重试，缺失字体会回退到系统字体。", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
