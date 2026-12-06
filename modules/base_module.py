from typing import Protocol

from config import AkimaConfig


class AkimaModule(Protocol):
    name: str

    def __init__(self, config: AkimaConfig): ...

    def get_tools(self) -> list: ...

    def prompt_block(self) -> str: ...  # "" если блок не нужен

    @staticmethod
    def is_enabled(config: AkimaConfig) -> bool: ...
