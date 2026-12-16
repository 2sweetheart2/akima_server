import os
import shutil
import traceback
from pathlib import Path
from typing import List, Union, Optional, Dict

from schemas import FolderPermission
from utils.idk import log
from utils.paths import AKIMA_FOLDER


class AkimaMemoryManager:
    name = "memory"

    def __init__(self, config=None):
        self.akima_folder = AKIMA_FOLDER
        os.makedirs(self.akima_folder, exist_ok=True)

        self._allowed_folders: Dict[str, Dict[str, bool]] = {
            # os.path.abspath(".\\model\\"): {
            #     "read": True,
            #     "write": True,
            #     "delete": True
            # },
            str(os.path.abspath(".")): {
                "read": True,
                "write": False,
                "delete": False
            }
        }

        for folder in self._allowed_folders:
            os.makedirs(folder, exist_ok=True)

    def get_tools(self):
        return [self.get_access_matrix, self.get_files, self.create_file, self.delete_file, self.read_data_from_file]

    def prompt_block(self) -> str:
        try:
            wm = Path("prompts") / 'memory_module.md'
            with open(wm, "r", encoding="utf-8") as f:
                return f.read()
        except Exception:
            traceback.print_exc()
            return ''

    @staticmethod
    def is_enabled(config) -> bool:
        return True

    def get_access_matrix(self) -> List[FolderPermission]:
        """
        Возвращает список Pydantic-классов, содержащих информацию
        обо всех доступных папках и правах доступа к ним.
        """
        matrix = []
        matrix.append(
            FolderPermission(
                folder_path=self.akima_folder,
                read=True,
                write=True,
                delete=True
            )
        )

        for folder, permissions in self._allowed_folders.items():
            matrix.append(
                FolderPermission(
                    folder_path=folder,
                    read=permissions.get("read", False),
                    write=permissions.get("write", False),
                    delete=permissions.get("delete", False)
                )
            )

        return matrix

    def _resolve_and_check_rights(self, base_path: str, action: str) -> None:
        """Внутренний метод проверки: входит ли base_path в разрешенные зоны и есть ли права на action"""
        base_path = os.path.abspath(base_path)
        akima_str = os.path.abspath(str(self.akima_folder))

        # --- 1. ПРИОРИТЕТНАЯ ПРОВЕРКА ДЛЯ AKIMA_FOLDER ---
        # Сравниваем буквы дисков [0]
        if os.path.splitdrive(akima_str)[0].lower() == os.path.splitdrive(base_path)[0].lower():
            # Приводим к общему знаменателю для корректного commonpath
            if os.path.commonpath([akima_str, base_path]) == akima_str:
                return  # В akima_folder разрешено ВСЁ. Выходим без проверки корня проекта.

        # --- 2. ПРОВЕРКА ОСТАЛЬНЫХ ПАПОК ПО СПЕЦИФИЧНОСТИ ---
        # ИСПРАВЛЕНО: Сортируем по длине ПУТИ x[0], то есть от самых глубоких папок к корню проекта
        sorted_allowed_folders = sorted(
            self._allowed_folders.items(),
            key=lambda x: len(x[0]),
            reverse=True
        )

        for allowed_folder, permissions in sorted_allowed_folders:
            allowed_folder_abs = os.path.abspath(allowed_folder)

            # Сравниваем только буквы дисков [0]
            if os.path.splitdrive(allowed_folder_abs)[0].lower() != os.path.splitdrive(base_path)[0].lower():
                continue

            if os.path.commonpath([allowed_folder_abs, base_path]) == allowed_folder_abs:
                if permissions.get(action, False):
                    return

                raise PermissionError(f"Операция '{action}' запрещена для папки: {base_path}")

        raise PermissionError(
            f"Доступ к пути заблокирован политикой безопасности (разные диски или нет прав): {base_path}")

    def _safe_path(self, action: str, file_path: str, file_name: Optional[str] = None) -> str:
        """Связывает пути, проверяет уязвимости Path Traversal и валидирует права доступа"""
        if file_name:
            target_path = os.path.abspath(os.path.join(file_path, file_name))
        else:
            target_path = os.path.abspath(file_path)

        self._resolve_and_check_rights(target_path, action)
        return target_path

    def get_files(self, custom_folder: Optional[str] = None, include_dirs: bool = False, only_dirs: bool = False) -> \
            List[str]:
        """Возвращает список файлов. Можно передать custom_folder из разрешенных.
        :param custom_folder: Внешняя разрешенная папка (если None, сканирует akima_folder).
        :param include_dirs: Если True, в массив добавятся и пути к папкам.
        :param only_dirs: Если True, метод вернет ТОЛЬКО папки, проигнорировав файлы.
        """
        try:
            log.info('[MEMORY MANAGER] Get files command.')
            folder_to_scan = os.path.abspath(custom_folder) if custom_folder else self.akima_folder
            self._resolve_and_check_rights(folder_to_scan, "read")

            results = []
            for root, dirs, files in os.walk(folder_to_scan):
                # 1. Если нужны папки
                if include_dirs or only_dirs:
                    for d in dirs:
                        full_dir_path = os.path.join(root, d)
                        # Считаем относительный путь от корня сканирования
                        rel_dir_path = os.path.relpath(full_dir_path, folder_to_scan)
                        # Добавляем косую черту в конец, чтобы визуально отличать папку от файла
                        results.append(full_dir_path + os.sep)

                # 2. Если нужны файлы (и не включен режим "только папки")
                if not only_dirs:
                    for file in files:
                        full_file_path = os.path.join(root, file)
                        rel_file_path = os.path.relpath(full_file_path, folder_to_scan)
                        results.append(full_file_path)

            # Сортируем для красивого и предсказуемого вывода
            return sorted(results)
        except Exception as e:
            return {"error": str(e)}

    def create_file(self, file_path: str, file_name: str, file_content: Union[str, bytes]) -> str:
        """Создает файл, если у папки есть права на 'write'"""
        try:
            target_dir = self._safe_path("write", file_path)
            os.makedirs(target_dir, exist_ok=True)
            log.info(f'[MEMORY MANAGER] Create file command ({file_path}/{file_name}). ')
            full_filepath = self._safe_path("write", file_path, file_name)

            mode = 'wb' if isinstance(file_content, bytes) else 'w'
            encoding = None if isinstance(file_content, bytes) else 'utf-8'

            with open(full_filepath, mode, encoding=encoding) as f:
                f.write(file_content)

            return full_filepath
        except Exception as e:
            return {"error": str(e)}

    def delete_file(self, file_path: str, file_name: Optional[str] = None) -> bool:
        """Удаляет файл или папку, если у нее есть права на 'delete'"""
        try:
            target = self._safe_path("delete", file_path, file_name)
            log.info(f'[MEMORY MANAGER] Delete file command ({file_path}/{file_name}). ')
            if not os.path.exists(target):
                return False

            if os.path.isdir(target):
                shutil.rmtree(target)
            else:
                os.remove(target)
            return True
        except Exception as e:
            return {"error": str(e)}

    def read_data_from_file(self, file_path: str, file_name: str, as_bytes: bool = False) -> Optional[
        Union[str, bytes]]:
        """Читает файл, если у папки есть права на 'read'"""
        try:
            log.info(f'[MEMORY MANAGER] Read file command ({file_path}/{file_name}). ')
            full_filepath = self._safe_path("read", file_path, file_name)

            if not os.path.exists(full_filepath) or os.path.isdir(full_filepath):
                return None

            mode = 'rb' if as_bytes else 'r'
            encoding = None if as_bytes else 'utf-8'

            with open(full_filepath, mode, encoding=encoding) as f:
                return f.read()
        except Exception as e:
            return {"error": str(e)}


if __name__ == "__main__":
    memory = AkimaMemoryManager()
    print(memory.get_access_matrix())
