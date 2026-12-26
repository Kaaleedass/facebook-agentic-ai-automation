"""Optional paragraph-aware chunking for longer imported posts/documents.
Short Facebook posts remain whole records; this avoids destroying post context."""
def chunk_text(text: str, max_chars: int=1200, overlap: int=120) -> list[str]:
    text=' '.join((text or '').split())
    if not text: return []
    if len(text)<=max_chars: return [text]
    chunks=[]; start=0
    while start<len(text):
        end=min(len(text),start+max_chars)
        if end<len(text):
            boundary=text.rfind(' ',start,end)
            if boundary>start+max_chars//2: end=boundary
        chunks.append(text[start:end].strip())
        if end>=len(text): break
        start=max(start+1,end-overlap)
    return chunks
