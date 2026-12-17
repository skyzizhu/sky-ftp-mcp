"""Local, opt-in vocabulary for metadata search. No MCP tool exposes the table."""
import json
import os
from pathlib import Path
import re
import tempfile
from zipfile import ZipFile

from . import config
from .versions import fold

FILE = "term-map.json"
HEADERS = {"code": ("映射词", "代号", "代码", "code"),
           "term": ("名词1", "全称", "真实名称", "专有名词", "名称", "term"),
           "aliases": ("名词2", "别名", "曾用名", "简称", "aliases")}
INVISIBLE = str.maketrans("", "", "\u200b\u200c\u200d\u2060\ufeff\xad")
MAX_ROWS = 2000


class InvalidMap(ValueError):
    pass


def _normalize(text):
    return fold(text).translate(INVISIBLE)


def _key(text):
    return "".join(_normalize(text).split())


def _cell(value, number):
    if (not isinstance(value, str) or len(value) > 120 or not _key(value)
            or re.search(r"[/\\\x00-\x1f]", value)):
        raise InvalidMap(f"第 {number} 行含空白、非法或超长词条，请检查映射词与名称。")
    return value.strip()


class Vocabulary:
    def __init__(self, rows):
        owners = {}
        self.rows = []
        for number, forms in rows:
            if len(self.rows) >= MAX_ROWS or not isinstance(forms, (list, tuple)) or not 2 <= len(forms) <= 22:
                raise InvalidMap("最多 2000 条映射，每条需有代号和名称，别名不超过 20 个。")
            distinct = {}
            for value in forms:
                word = _cell(value, number)
                key = _key(word)
                owner = owners.setdefault(key, len(self.rows))
                if owner != len(self.rows):
                    raise InvalidMap(f"第 {number} 行与前面的词条冲突。同一写法不能指向多个代号。")
                distinct.setdefault(key, word)
            if len(distinct) < 2:
                raise InvalidMap(f"第 {number} 行的代号和名称不能完全相同。")
            self.rows.append(list(distinct.values()))
        if not owners:
            raise InvalidMap("没有有效词条，请核对表头和内容。")
        self.owners = owners
        # Longest match wins. A short ASCII code must not match part of a longer identifier.
        patterns = []
        for name in sorted(owners, key=len, reverse=True):
            left = r"(?<![a-z0-9])" if name[0].isascii() and name[0].isalnum() else ""
            right = r"(?![a-z0-9])" if name[-1].isascii() and name[-1].isalnum() else ""
            patterns.append(left + r"\s*".join(map(re.escape, name)) + right)
        # Reject most character positions before testing any of the alternatives.
        initials = re.escape("".join(sorted({word[0] for word in owners})))
        self.pattern = re.compile(f"(?=[{initials}])(?:" + "|".join(patterns) + ")")

    def rewrite(self, text, *, capture=None, restrict=None):
        # Internal markers are never legal path characters. Keep the index and real paths unchanged.
        def marker(hit):
            key = self.owners["".join(hit[0].split())]
            if capture is not None:
                capture.setdefault(key, hit[0])
            if restrict is not None and key not in restrict:
                return hit[0]
            return "\x01" + str(key) + "\x01"
        return self.pattern.sub(marker, _normalize(text))

    @staticmethod
    def display_group(family, labels):
        # Use only terms present in the actual query as group labels.
        return re.sub(r"\x01(\d+)\x01", lambda m: labels[int(m[1])], family)

    @property
    def summary(self):
        return f"{len(self.rows)} 条映射，{sum(len(row)-2 for row in self.rows)} 个别名"


def _columns(values):
    names = [fold(str(c.value or "")).strip() for c in values]
    result = {}
    for key, aliases in HEADERS.items():
        matches = [i for i, name in enumerate(names) if name in aliases]
        if len(matches) > 1:
            raise InvalidMap("发现重复的映射列，请核对表头。")
        if matches:
            result[key] = matches[0]
    return result if "term" in result and "code" in result else None


def read_excel(path):
    # Lazy import keeps the MCP stdio startup independent of the workbook reader.
    from openpyxl import load_workbook
    try:
        if Path(path).stat().st_size > 8_000_000:
            raise InvalidMap("表格过大，请提供精简的映射表。")
        with ZipFile(path) as z:
            if len(z.infolist()) > 512 or sum(i.file_size for i in z.infolist()) > 32_000_000:
                raise InvalidMap("表格解压后过大，请提供精简的映射表。")
        book = load_workbook(path, read_only=True, data_only=False, keep_links=False)
        records = []
        try:
            sheet = book.active
            if sheet is None:
                raise InvalidMap("未找到活动工作表。")
            cols = None
            for number, cells in enumerate(sheet.iter_rows(max_col=40), 1):
                if number > 10000:
                    raise InvalidMap("请删除多余空行，仅保留映射表。")
                if not cols:
                    if number > 10:
                        break
                    cols = _columns(cells)
                    continue
                if any(cells[i].data_type in ("f", "e") for i in cols.values()):
                    raise InvalidMap(f"第 {number} 行包含公式或错误值，请改用纯文本。")
                values = {k: cells[i].value for k, i in cols.items()}
                if all(v is None or not str(v).strip() for v in values.values()):
                    continue
                aliases = re.split(r"[,，、;；|\n]+", str(values.get("aliases") or ""))
                records.append((number, [values["code"], values["term"],
                                         *(a.strip() for a in aliases if a.strip())]))
            if not cols:
                raise InvalidMap("活动工作表前十行需包含「映射词」「名词1」，可选「名词2」。")
        finally:
            book.close()
        return Vocabulary(records)
    except InvalidMap:
        raise
    except Exception:
        raise InvalidMap("无法读取，请检查文件是否为有效、未加密的 .xlsx 表格。") from None


def save(table):
    config.HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = tempfile.NamedTemporaryFile("w", dir=config.HOME, encoding="utf8",
                                       prefix=".teamftp-", delete=False)
    try:
        with temp:
            json.dump(table.rows, temp, ensure_ascii=False)
        os.replace(temp.name, config.HOME / FILE)
    except BaseException:
        Path(temp.name).unlink(missing_ok=True)
        raise


def load():
    try:
        raw = (config.HOME / FILE).read_text(encoding="utf8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError):
        raise InvalidMap("无法读取本机映射表，请检查权限或重新导入。") from None
    try:
        rows = json.loads(raw)
        if not isinstance(rows, list):
            raise ValueError
        return Vocabulary(enumerate(rows, 1))
    except (TypeError, ValueError):
        raise InvalidMap("本机映射表无效，请重新导入或使用 use_mapping=false 按原词查找。") from None
