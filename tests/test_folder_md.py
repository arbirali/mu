import os
import tempfile
import typing as t
import unittest
from pathlib import Path

from mu import units
from mu.exceptions import MuError
from mu.formats.folder_md.reader import Reader, compile_course
from mu.main import detect_input_format


class FolderMarkdownTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_dir.cleanup)
        self.root = Path(tmp_dir.name)

    def write(self, files: t.Dict[str, str]) -> None:
        """
        Create files in the course folder, from a {relative path: content} dict.
        """
        for relative_path, content in files.items():
            path = self.root / relative_path
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")

    def write_course(self, units_content: t.Optional[t.Dict[str, str]] = None) -> None:
        """
        Create a course with one chapter and one sequential.
        """
        self.write(
            {
                "index.md": "---\ntitle: My Course\n---\n",
                "ch/index.md": "---\ntitle: Chapter\n---\n",
                "ch/seq/index.md": "---\ntitle: Sequential\n---\n",
            }
        )
        self.write(
            {
                f"ch/seq/{name}": content
                for name, content in (units_content or {}).items()
            }
        )

    def read(self) -> units.Course:
        return Reader(str(self.root)).read()

    def first_sequential(self) -> units.Collection:
        chapter = self.read().children[0]
        assert isinstance(chapter, units.Collection)
        sequential = chapter.children[0]
        assert isinstance(sequential, units.Collection)
        return sequential

    def test_course_attributes(self) -> None:
        self.write(
            {
                "index.md": """---
title: My Course
org: Testing Org
course: "a \\"quoted\\" course"
url_name: 2024
---
"""
            }
        )
        course = self.read()
        self.assertEqual("My Course", course.title)
        self.assertEqual("Testing Org", course.attributes["olx-org"])
        self.assertEqual('a "quoted" course', course.attributes["olx-course"])
        self.assertEqual("2024", course.attributes["olx-url_name"])

    def test_course_default_attributes(self) -> None:
        self.write({"index.md": ""})
        course = self.read()
        self.assertEqual("Untitled Course", course.title)
        self.assertEqual("org", course.attributes["olx-org"])
        self.assertEqual("course", course.attributes["olx-course"])
        self.assertEqual("course", course.attributes["olx-url_name"])

    def test_order(self) -> None:
        self.write(
            {
                "index.md": "",
                "a/index.md": "---\ntitle: Second chapter\norder: 2\n---\n",
                "b/index.md": "---\ntitle: First chapter\norder: 1\n---\n",
                "b/x/index.md": "---\ntitle: Second sequential\n---\n",
                "b/y/index.md": "---\ntitle: First sequential\norder: '1'\n---\n",
                "b/y/a.md": "---\ntitle: Second unit\n---\nhello\n",
                "b/y/b.md": "---\ntitle: First unit\norder: 1\n---\nhello\n",
            }
        )
        course = self.read()
        self.assertEqual(
            ["First chapter", "Second chapter"], [c.title for c in course.children]
        )
        chapter = course.children[0]
        assert isinstance(chapter, units.Collection)
        self.assertEqual(
            ["First sequential", "Second sequential"],
            [s.title for s in chapter.children],
        )
        sequential = chapter.children[0]
        assert isinstance(sequential, units.Collection)
        self.assertEqual(
            ["First unit", "Second unit"], [u.title for u in sequential.children]
        )

    def test_hidden(self) -> None:
        self.write(
            {
                "index.md": "",
                "a/index.md": "---\ntitle: Hidden chapter\nhidden: true\n---\n",
                "b/index.md": "---\ntitle: Visible chapter\n---\n",
                "b/x/index.md": "---\ntitle: Draft sequential\ndraft: yes\n---\n",
                "b/y/index.md": "---\ntitle: Visible sequential\n---\n",
                "b/y/a.md": "---\ntitle: Hidden unit\nhidden: 'true'\n---\nhello\n",
                "b/y/b.md": "---\ntitle: Visible unit\nhidden: 'false'\n---\nhi\n",
            }
        )
        course = self.read()
        self.assertEqual(["Visible chapter"], [c.title for c in course.children])
        chapter = course.children[0]
        assert isinstance(chapter, units.Collection)
        self.assertEqual(["Visible sequential"], [s.title for s in chapter.children])
        sequential = chapter.children[0]
        assert isinstance(sequential, units.Collection)
        self.assertEqual(["Visible unit"], [u.title for u in sequential.children])

    def test_untitled_unit_is_a_vertical(self) -> None:
        self.write_course({"my-unit.md": "Some text\n"})
        content = compile_course(self.root)
        self.assertIn("#### my-unit\n", content)
        sequential = self.first_sequential()
        self.assertEqual(1, len(sequential.children))
        vertical = sequential.children[0]
        self.assertIsInstance(vertical, units.Collection)
        self.assertEqual("my-unit", vertical.title)

    def test_title_with_braces(self) -> None:
        self.write_course({"unit.md": "---\ntitle: Intro {draft}\n---\nhello\n"})
        unit = self.first_sequential().children[0]
        self.assertEqual("Intro {draft}", unit.title)

    def test_front_matter_with_dashes_and_crlf(self) -> None:
        self.write_course(
            {
                "a.md": "---\ntitle: 'A --- B'\n---\nfirst\n\n---\n\nafter rule\n",
                "b.md": "---\r\ntitle: CRLF\r\norder: 2\r\n---\r\ntext\r\n",
            }
        )
        content = compile_course(self.root)
        self.assertIn("#### A --- B\n\nfirst\n\n---\n\nafter rule\n", content)
        self.assertIn("#### CRLF\n", content)
        self.assertNotIn("title:", content)

    def test_skipped_files_are_logged(self) -> None:
        self.write_course({"unit.md": "hello"})
        self.write(
            {
                "no-index/seq/index.md": "",
                "stray.md": "lost",
                "ch/stray.md": "lost",
                "ch/seq/sub/unit.md": "lost",
                "ch/index.md": "---\ntitle: Chapter\n---\nSome ignored text\n",
            }
        )
        with self.assertLogs("mu.formats.folder_md.reader", level="WARNING") as logs:
            content = compile_course(self.root)
        output = "\n".join(logs.output)
        self.assertIn("no-index: it does not contain an index.md file", output)
        self.assertIn(f"Ignoring {self.root / 'stray.md'}", output)
        self.assertIn(f"Ignoring {self.root / 'ch' / 'stray.md'}", output)
        self.assertIn(f"Ignoring {self.root / 'ch' / 'seq' / 'sub'}", output)
        self.assertIn("Ignoring the body of the chapter index file", output)
        self.assertNotIn("lost", content)
        self.assertNotIn("Some ignored text", content)

    def test_html_comments_in_index_are_not_logged(self) -> None:
        self.write({"index.md": "---\ntitle: Course\n---\n<!-- a note -->\n"})
        with self.assertNoLogs("mu.formats.folder_md.reader", level="WARNING"):
            compile_course(self.root)

    def test_invalid_front_matter(self) -> None:
        for content in [
            "---\n- a list\n---\n",
            "---\ntitle: [unclosed\n---\n",
            "---\norder: first\n---\n",
            "---\nhidden: maybe\n---\n",
        ]:
            with self.subTest(content=content):
                self.write_course({"unit.md": content})
                with self.assertRaises(MuError) as context:
                    compile_course(self.root)
                self.assertIn("unit.md", context.exception.args[0])

    def test_missing_course_index(self) -> None:
        with self.assertRaises(MuError):
            compile_course(self.root)
        with self.assertRaises(MuError):
            Reader(str(self.root / "missing"))

    def test_keep_merged_file(self) -> None:
        self.write_course()
        os.environ["MU_DEBUG_FOLDER_MD"] = "1"
        self.addCleanup(os.environ.pop, "MU_DEBUG_FOLDER_MD")
        with self.assertLogs("mu.formats.folder_md.reader", level="WARNING") as logs:
            self.read()
        merged_path = logs.output[0].split("Merged Markdown file kept at: ")[1]
        self.addCleanup(os.unlink, merged_path)
        self.assertTrue(os.path.exists(merged_path))

    def test_detect_input_format(self) -> None:
        self.assertEqual("olx", detect_input_format(str(self.root)))
        self.write({"index.md": ""})
        self.assertEqual("folder_md", detect_input_format(str(self.root)))
        self.write({"course.xml": "<course/>"})
        self.assertEqual("olx", detect_input_format(str(self.root)))
        self.assertEqual("md", detect_input_format("course.md"))
        self.assertEqual("html", detect_input_format("course.html"))
