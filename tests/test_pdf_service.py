"""PDF attachments reach every model in a form it can read."""
import unittest
from unittest import mock

from daemon.models.recipe import Recipe, RecipeIntegration, RecipeUI
from daemon.routers.anthropic_proxy import _anthropic_to_openai
from daemon.services import pdf_service

PDF = "data:application/pdf;base64,JVBERi0xLjQK"


def llm(*tags):
    return Recipe(name="m", slug="m", category="llm", tags=list(tags),
                  integration=RecipeIntegration(), ui=RecipeUI(type="api-only", port=8000, proxy=True))


def chat(*parts):
    return {"messages": [{"role": "user", "content": [{"type": "text", "text": "Read this"}, *parts]}]}


FILE = {"type": "file", "file": {"filename": "note.pdf", "file_data": PDF}}


class PdfServiceTests(unittest.TestCase):
    def setUp(self):
        for name, value in (("_text", ""), ("_pages", ["data:image/png;base64,P1", "data:image/png;base64,P2"]),
                            ("_page_count", 2)):
            patch = mock.patch.object(pdf_service, name, return_value=value)
            setattr(self, name, patch.start())
            self.addCleanup(patch.stop)

    def test_a_model_that_reads_pdfs_gets_the_file_as_sent(self):
        for part in (FILE, {"type": "image_url", "image_url": {"url": PDF}}):
            body = chat(part)
            self.assertFalse(pdf_service.normalize(body, llm("vision", "pdf")))
            self.assertEqual(body["messages"][0]["content"][1], part)

    def test_a_pdf_with_text_becomes_its_text(self):
        self._text.return_value = "PDF SECRET CODE: ORBIT-531"
        body = chat(FILE)
        self.assertTrue(pdf_service.normalize(body, llm("vision")))
        self.assertEqual(body["messages"][0]["content"][1],
                         {"type": "text", "text": "[PDF attachment: note.pdf]\nPDF SECRET CODE: ORBIT-531"})

    def test_a_scan_becomes_its_pages_for_a_vision_model(self):
        body = chat({"type": "image_url", "image_url": {"url": PDF}})
        self.assertTrue(pdf_service.normalize(body, llm("vision")))
        content = body["messages"][0]["content"]
        self.assertIn("here are its 2 pages as pictures", content[1]["text"])
        self.assertEqual([p["image_url"]["url"] for p in content[2:]],
                         ["data:image/png;base64,P1", "data:image/png;base64,P2"])

    def test_a_long_scan_says_how_many_pages_were_shown(self):
        self._page_count.return_value = 40
        body = chat(FILE)
        pdf_service.normalize(body, llm("vision"))
        self.assertIn("here are the first 2 of its 40 pages", body["messages"][0]["content"][1]["text"])

    def test_a_scan_for_a_text_only_model_says_so(self):
        body = chat(FILE)
        pdf_service.normalize(body, llm())
        self.assertIn("no text layer", body["messages"][0]["content"][1]["text"])
        self._pages.assert_not_called()

    def test_bare_base64_counts_as_a_pdf(self):
        self._text.return_value = "hello"
        body = chat({"type": "file", "file": {"file_data": PDF.split(",", 1)[1]}})
        self.assertTrue(pdf_service.normalize(body, llm()))
        self.assertEqual(body["messages"][0]["content"][1]["text"], "[PDF attachment: attachment.pdf]\nhello")

    def test_other_files_are_left_alone(self):
        part = {"type": "file", "file": {"filename": "a.txt", "file_data": "data:text/plain;base64,aGk="}}
        body = chat(part)
        self.assertFalse(pdf_service.normalize(body, llm()))
        self.assertEqual(body["messages"][0]["content"][1], part)

    def test_responses_input_file_becomes_input_parts(self):
        body = {"input": [{"role": "user", "content": [
            {"type": "input_file", "filename": "note.pdf", "file_data": PDF}]}]}
        self.assertTrue(pdf_service.normalize(body, llm("vision")))
        self.assertEqual([p["type"] for p in body["input"][0]["content"]],
                         ["input_text", "input_image", "input_image"])
        self.assertEqual(body["input"][0]["content"][1]["image_url"], "data:image/png;base64,P1")


class AnthropicDocumentTests(unittest.TestCase):
    def test_pdf_and_text_documents_are_translated(self):
        body = {"messages": [{"role": "user", "content": [
            {"type": "document", "title": "note.pdf",
             "source": {"type": "base64", "media_type": "application/pdf", "data": "JVBERi0xLjQK"}},
            {"type": "document", "source": {"type": "text", "media_type": "text/plain", "data": "plain words"}},
            {"type": "text", "text": "What does it say?"},
        ]}]}
        content = _anthropic_to_openai(body, "m")["messages"][0]["content"]
        self.assertEqual(content[0], {"type": "file", "file": {"filename": "note.pdf", "file_data": PDF}})
        self.assertEqual(content[1], {"type": "text", "text": "[Document]\nplain words"})

    def test_a_pdf_read_by_a_tool_reaches_the_model(self):
        body = {"messages": [
            {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "Read", "input": {}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": [
                {"type": "document",
                 "source": {"type": "base64", "media_type": "application/pdf", "data": "JVBERi0xLjQK"}}]}]},
        ]}
        messages = _anthropic_to_openai(body, "m")["messages"]
        self.assertEqual(messages[-1]["content"][1]["type"], "file")


if __name__ == "__main__":
    unittest.main()
