class SentenceBuffer:
    PUNCTUATION = ".!?;:\n"

    def __init__(
            self,
            min_chars: int = 100,
            max_chars: int = 100,
    ):
        self.min_chars = min_chars
        self.max_char = max_chars
        self.buffer = ""

    def add(self, text: str) -> list[str]:
        self.buffer += text

        chunks = []

        while True:
            split_at = self._find_split()

            if split_at == -1:
                break

            chunk = self.buffer[:split_at].strip()

            self.buffer = self.buffer[split_at:].lstrip()

            if chunk:
                chunks.append(chunk)

        return chunks

    def flush(self) -> str | None:
        text = self.buffer.strip()
        self.buffer = ""

        return text or None

    def _find_split(self) -> int:
        # Сначала ищем естественную границу.
        for i, char in enumerate(self.buffer):
            if char in self.PUNCTUATION:
                if char == ".":
                    # Если следующая за ней буква ТОЖЕ точка — не режем тут, пропускаем
                    if i + 1 < len(self.buffer) and self.buffer[i + 1] == ".":
                        continue
                    # Если предыдущая буква БЫЛА точкой — мы всё еще внутри "...", пропускаем
                    if i - 1 >= 0 and self.buffer[i - 1] == ".":
                        continue
                return i + 1

        # Если предложение очень длинное —
        # режем примерно по пробелу.
        if len(self.buffer) >= self.min_chars:
            return len(self.buffer)

        return -1
