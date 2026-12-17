"""Run: .venv\\Scripts\\python test_retrieval.py"""

from app import PARAGRAPHS, terms, top_paragraphs

assert terms("How do Plants make their leaves?") == {"plant", "make", "leave"}
assert top_paragraphs("qwzx vbnm") == []
assert top_paragraphs("what is the") == []  # stopwords only

longest = max(range(len(PARAGRAPHS)), key=lambda i: len(PARAGRAPHS[i]))
got = top_paragraphs(PARAGRAPHS[longest])
assert longest + 1 in got and len(got) <= 3 and got == sorted(got), got

print("ok")
