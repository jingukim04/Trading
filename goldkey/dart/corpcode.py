"""DART 고유번호(corpCode.xml). ZIP을 data/dart/에 두고 corp_code_refresh_days(7일)마다 다시 받는다."""

from __future__ import annotations

import io
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree as ET

from goldkey.config import ROOT
from goldkey.dart.api import CORP_CODE
from goldkey.dart.client import DartClient

DART_DIR = ROOT / "data" / "dart"
ZIP_NAME = "corpCode.zip"


@dataclass(frozen=True)
class CorpEntry:
    corp_code: str
    corp_name: str
    stock_code: str
    modify_date: str


def parse_corp_zip(data: bytes) -> list[CorpEntry]:
    """ZIP 안 XML의 <list>마다 corp_code·corp_name·stock_code·modify_date. 상장사(stock_code 6자리)만."""
    out = []
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        name = next((n for n in zf.namelist() if n.lower().endswith(".xml")), None)
        if name is None:
            raise ValueError("corpCode ZIP 안에 XML이 없습니다.")
        with zf.open(name) as f:
            for _, el in ET.iterparse(f, events=("end",)):
                if el.tag != "list":
                    continue
                sc = (el.findtext("stock_code") or "").strip()
                if len(sc) == 6:
                    out.append(CorpEntry(corp_code=(el.findtext("corp_code") or "").strip(),
                                         corp_name=(el.findtext("corp_name") or "").strip(), stock_code=sc,
                                         modify_date=(el.findtext("modify_date") or "").strip()))
                el.clear()
    return out


def is_fresh(path: Path, days: int, now: float | None = None) -> bool:
    return path.exists() and ((now or time.time()) - path.stat().st_mtime) < days * 86400


async def load_corp_codes(client: DartClient, *, refresh_days: int, dir_: Path = DART_DIR,
                          force: bool = False) -> tuple[list[CorpEntry], bool]:
    """(목록, 새로 받았는지). ZIP이 refresh_days보다 새것이면 호출 없이 파일을 읽는다."""
    path = dir_ / ZIP_NAME
    downloaded = False
    if force or not is_fresh(path, refresh_days):
        data = await client.get_bytes(CORP_CODE)
        entries = parse_corp_zip(data)       # 깨진 파일이면 저장 전에 예외
        dir_.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)
        downloaded = True
        return entries, downloaded
    return parse_corp_zip(path.read_bytes()), downloaded
