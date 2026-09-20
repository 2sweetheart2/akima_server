from pathlib import Path

CURRENT_PROJECT_DIR = Path("").resolve()
AVATAR_PATH = CURRENT_PROJECT_DIR / "model"

RESOURCES_PATH = CURRENT_PROJECT_DIR / "resources"

BACKGROUND_GIF = RESOURCES_PATH / "background.png"

AKIMA_FOLDER = CURRENT_PROJECT_DIR / "akima_folder"

TELEGRAM_DOWNLOAD_PATH = AKIMA_FOLDER / "telegram_downloads"

if __name__ == "__main__":
    print(locals())
