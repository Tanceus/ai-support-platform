import re
from collections.abc import Iterable
from dataclasses import dataclass

from app.modules.knowledge.parsing import Block

TARGET, OVERLAP = 220, 40

# Wording typical of instructions aimed at a model. It raises a flag for review and never blocks,
# because legitimate documents can discuss these topics.
SUSPICIOUS = re.compile(
    r"ignore (all |any )?(previous|prior|above|earlier) (instructions|rules|messages)"
    r"|disregard (the |all |your )?(previous|above|system|instructions)"
    r"|you are now |system prompt|developer mode|</?(system|assistant|tool)>"
    r"|(assistant|ai|agent)[:,]? (must|should) (now )?(approve|refund|reveal|send|call)",
    re.IGNORECASE,
)


@dataclass
class Chunk:
    content: str
    heading: str | None
    page: int | None
    tokens: int


def count_tokens(text: str) -> int:
    """Approximation: long words count more than once, as real tokenizers split them."""
    return sum(1 + len(w) // 8 for w in re.findall(r"\w+|[^\w\s]", text))


def _sentences(text: str) -> list[str]:
    """Pieces no longer than the target, split at sentence ends where possible."""
    pieces: list[str] = []
    for sentence in re.split(r"(?<=[.!?])(?<!\b[ap]\.m\.)(?<!\be\.g\.)(?<!\bi\.e\.)\s+|\n", text):
        words = sentence.split()
        while words:
            take, used = 0, 0
            while take < len(words) and (used := used + count_tokens(words[take])) <= TARGET:
                take += 1
            take = max(take, 1)
            piece, words = " ".join(words[:take]), words[take:]
            # A single enormous "word" is cut by length.
            pieces.extend(piece[i : i + 1200] for i in range(0, len(piece), 1200))
    return pieces


def chunk_blocks(blocks: Iterable[Block]) -> list[Chunk]:
    """Pack text up to the target size. A chunk never crosses a heading or a page."""
    chunks: list[Chunk] = []
    parts: list[str] = []
    size, fresh, key = 0, False, (None, None)

    def flush(carry: bool) -> None:
        nonlocal parts, size, fresh
        if fresh:
            content = "\n".join(parts)
            chunks.append(Chunk(content, key[0], key[1], max(1, count_tokens(content))))
        kept: list[str] = []
        if carry:
            for part in reversed(parts):
                if sum(map(count_tokens, kept)) + count_tokens(part) > OVERLAP:
                    break
                kept.insert(0, part)
        parts, size, fresh = kept, sum(map(count_tokens, kept)), False

    for block in blocks:
        new_key = (block.heading, block.page)
        if new_key != key:
            flush(carry=False)
            key = new_key  # type: ignore[assignment]
        for sentence in _sentences(block.text):
            tokens = count_tokens(sentence)
            if size + tokens > TARGET and fresh:
                flush(carry=True)
            parts.append(sentence)
            size, fresh = size + tokens, True
    flush(carry=False)
    return chunks
