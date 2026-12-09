"""
Read a course written as a folder tree of Markdown files.

Expected folder structure::

    course_folder/
    ├── index.md                  (course metadata)
    ├── chapter1/
    │   ├── index.md              (chapter metadata)
    │   ├── sequential1/
    │   │   ├── index.md          (sequential metadata)
    │   │   ├── unit1.md
    │   │   └── unit2.md
    │   └── sequential2/
    │       └── ...
    └── chapter2/
        └── ...

The files are merged into a single Markdown document, which is then parsed by the
single-file Markdown reader. Set the MU_DEBUG_FOLDER_MD=1 environment variable to
keep the merged file on disk.
"""
import logging
import os
import re
import tempfile
import typing as t
from pathlib import Path

import yaml

from mu.exceptions import MuError
from mu.formats.md.reader import Reader as MarkdownReader

logger = logging.getLogger(__name__)

INDEX_FILENAME = "index.md"
DEFAULT_ORDER = 9999
DEBUG_ENV_VAR = "MU_DEBUG_FOLDER_MD"
COURSE_ATTRIBUTES = {"org": "org", "course": "course", "url_name": "course"}

# Front matter is delimited by two lines that contain only "---".
FRONT_MATTER_RE = re.compile(
    r"\A---[ \t]*\r?\n(?P<yaml>.*?)^---[ \t]*\r?$\n?", re.DOTALL | re.MULTILINE
)
HTML_COMMENT_RE = re.compile(r"<!--.*?(-->|\Z)", re.DOTALL)
TRUE_STRINGS = {"true", "yes", "on", "1"}
FALSE_STRINGS = {"false", "no", "off", "0", ""}


class MarkdownFile:
    """
    A Markdown file, split into front matter and body.
    """

    def __init__(self, path: Path, front_matter: t.Dict[str, t.Any], body: str):
        self.path = path
        self.front_matter = front_matter
        self.body = body
        # Validate values early, so that errors point to the right file
        self.order = self._get_order()
        self.hidden = self._get_bool("hidden") or self._get_bool("draft")

    @classmethod
    def load(cls, path: Path) -> "MarkdownFile":
        text = path.read_text(encoding="utf-8")
        match = FRONT_MATTER_RE.match(text)
        if not match:
            return cls(path, {}, text)
        try:
            front_matter = yaml.safe_load(match.group("yaml"))
        except yaml.YAMLError as e:
            raise MuError(f"Invalid YAML front matter in {path}: {e}") from e
        if front_matter is None:
            front_matter = {}
        if not isinstance(front_matter, dict):
            raise MuError(
                f"Front matter in {path} must be a mapping of keys to values,"
                f" not {type(front_matter).__name__}"
            )
        return cls(path, front_matter, text[match.end() :])

    def title(self, default: str) -> str:
        title = self.front_matter.get("title")
        return default if title is None else str(title)

    def has_text(self) -> bool:
        """
        Return True if the body contains text outside of HTML comments.
        """
        return bool(HTML_COMMENT_RE.sub("", self.body).strip())

    def _get_order(self) -> int:
        value = self.front_matter.get("order", DEFAULT_ORDER)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
        if isinstance(value, str):
            try:
                return int(value.strip())
            except ValueError:
                pass
        raise MuError(f"'order' must be an integer in {self.path}, got {value!r}")

    def _get_bool(self, key: str) -> bool:
        value = self.front_matter.get(key)
        if value is None or isinstance(value, bool):
            return bool(value)
        if isinstance(value, str):
            if value.strip().lower() in TRUE_STRINGS:
                return True
            if value.strip().lower() in FALSE_STRINGS:
                return False
        raise MuError(f"'{key}' must be true or false in {self.path}, got {value!r}")


class Reader(MarkdownReader):
    def __init__(self, folder_path: str) -> None:
        root = Path(folder_path)
        if not root.is_dir():
            raise MuError(f"Folder does not exist: {folder_path}")

        merged_content = compile_course(root)
        keep_merged_file = os.environ.get(DEBUG_ENV_VAR) == "1"

        # The Markdown reader runs pandoc, which reads from a file
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".md", delete=False, encoding="utf-8"
        ) as merged_file:
            merged_file.write(merged_content)
        try:
            super().__init__(merged_file.name)
        finally:
            if keep_merged_file:
                logger.warning("Merged Markdown file kept at: %s", merged_file.name)
            else:
                os.unlink(merged_file.name)


def compile_course(root: Path) -> str:
    """
    Merge the course folder into a single Markdown document.
    """
    index_path = root / INDEX_FILENAME
    if not index_path.is_file():
        raise MuError(f"Course index.md not found: {index_path}")
    course = MarkdownFile.load(index_path)
    warn_if_index_has_text(course, "course")

    attributes = " ".join(
        f'olx-{key}="{escape_attribute(course.front_matter.get(key, default))}"'
        for key, default in COURSE_ATTRIBUTES.items()
    )
    lines = [f"# {escape_title(course.title('Untitled Course'))} {{{attributes}}}", ""]

    for chapter in list_folders(root, "chapter"):
        lines += [f"## {escape_title(chapter.title(chapter.path.parent.name))}", ""]
        for sequential in list_folders(chapter.path.parent, "sequential"):
            sequential_title = sequential.title(sequential.path.parent.name)
            lines += [f"### {escape_title(sequential_title)}", ""]
            for unit in list_units(sequential.path.parent):
                lines += [f"#### {escape_title(unit.title(unit.path.stem))}", ""]
                lines += [unit.body.strip(), ""]

    return "\n".join(lines).strip() + "\n"


def list_folders(parent: Path, kind: str) -> t.List[MarkdownFile]:
    """
    Return the index.md files of the visible sub-folders, sorted by order, then by
    folder name.
    """
    indexes = []
    for path in sorted(parent.iterdir()):
        if path.name.startswith("."):
            continue
        if path.is_dir():
            index_path = path / INDEX_FILENAME
            if not index_path.is_file():
                logger.warning(
                    "Skipping %s folder %s: it does not contain an index.md file",
                    kind,
                    path,
                )
                continue
            index = MarkdownFile.load(index_path)
            if index.hidden:
                logger.info("Skipping hidden %s: %s", kind, path)
                continue
            warn_if_index_has_text(index, kind)
            indexes.append(index)
        elif path.suffix == ".md" and path.name != INDEX_FILENAME:
            warn_misplaced(path)
    return sorted(indexes, key=lambda index: (index.order, index.path.parent.name))


def list_units(sequential: Path) -> t.List[MarkdownFile]:
    """
    Return the visible unit files of a sequential, sorted by order, then by file
    name.
    """
    units = []
    for path in sorted(sequential.iterdir()):
        if path.name.startswith(".") or path.name == INDEX_FILENAME:
            continue
        if path.is_dir():
            warn_misplaced(path)
        elif path.suffix == ".md":
            unit = MarkdownFile.load(path)
            if unit.hidden:
                logger.info("Skipping hidden unit: %s", path)
                continue
            units.append(unit)
    return sorted(units, key=lambda unit: (unit.order, unit.path.name))


def warn_if_index_has_text(index: MarkdownFile, kind: str) -> None:
    if index.has_text():
        logger.warning(
            "Ignoring the body of the %s index file %s: index files should only"
            " contain front matter and HTML comments",
            kind,
            index.path,
        )


def warn_misplaced(path: Path) -> None:
    logger.warning(
        "Ignoring %s: units must be Markdown files in a"
        " <course>/<chapter>/<sequential>/ folder",
        path,
    )


def escape_attribute(value: t.Any) -> str:
    """
    Escape a value for use in a quoted Pandoc attribute.
    """
    return str(value).replace("\\", "\\\\").replace('"', '\\"')


def escape_title(title: str) -> str:
    """
    Escape curly braces, so that Pandoc does not parse them as header attributes.
    """
    return title.replace("{", "\\{").replace("}", "\\}")
