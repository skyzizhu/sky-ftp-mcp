"""Normalize filenames for candidate grouping without reading document contents."""
from pathlib import PurePosixPath
import re
import unicodedata


def fold(text):
    return unicodedata.normalize("NFKC", text).casefold()


# Plain integers are often project identifiers. Require explicit markers or dotted versions.
DATE = r"20\d{2}[-._年]?(?:0[1-9]|1[0-2])[-._月]?(?:0[1-9]|[12]\d|3[01])日?"
NUMBER = r"(?:v(?:er(?:sion)?)?|rev|修订版?|版本|第)\s*\d+(?:\.\d+){0,4}版?"
SEMVER = r"\d{1,3}(?:\.\d{1,4}){1,4}"
PREFIX = re.compile(r"^[(【\[]?("+NUMBER+"|"+DATE+"|"+SEMVER+r")(?:[)】\]\s_-]+|(?=《))",re.I)
REVISION = re.compile(
    r"(?:[\s_.\-(\[【]*("+NUMBER+"|"+DATE+
    r"|初稿|草稿|修订稿|修订版|送审稿|评审稿|定稿|最终稿|最终版|正式版|终稿|final|draft"
    r")|(?:[\s_\-(\[【]+|(?<=》))("+SEMVER+r"))[\s)\]】]*$",re.I)


def family_parts(stem):
    stem = unicodedata.normalize("NFKC",stem).strip()
    before,after = [],[]
    while (match := PREFIX.match(stem)) and match.end()<len(stem):
        before.append(match[1])
        stem = stem[match.end():]
    while match := REVISION.search(stem):
        rest = stem[:match.start()].strip()
        if not rest:
            break
        after.append(match[1] or match[2])
        stem = rest
    # Allow a short department / date annotation only after a delimited title
    # with a revision prefix. Keep unquoted project and chapter qualifiers.
    title = re.fullmatch(r"《([^《》]+)》(.*)",stem)
    if title and (not title[2] or before and re.fullmatch(r"[\s_-]+[\w ()-]{1,24}",title[2])):
        stem = title[1]
    labels = before + list(reversed(after))
    version = next((t for t in labels if re.fullmatch(NUMBER+"|"+SEMVER,t,re.I)), "")
    number = ".".join(n.zfill(10) for n in re.findall(r"\d+",version))
    return re.sub(r"[\s_-]+","",fold(stem)), " ".join(labels),number


def split_title(name):
    suffix = PurePosixPath(name).suffix
    if (re.fullmatch(r"\.(?:[^\W\d]|[0-9]+[a-zA-Z])[\w+-]{0,31}",suffix)
            and not REVISION.fullmatch(suffix[1:])):
        return name.removesuffix(suffix),suffix
    return name,""


def file_fields(name):
    stem,ext = split_title(name)
    return fold(ext.lstrip(".")), *family_parts(stem)
