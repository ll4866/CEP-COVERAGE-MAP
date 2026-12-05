
from pathlib import Path
import requests

# Project folders
PROJECT_DIR = Path(__file__).resolve().parent.parent
SOURCE_DIR = PROJECT_DIR / "data" / "source"

SOURCE_DIR.mkdir(parents=True, exist_ok=True)

# Official IBGE download: São Paulo (UF35)
URL = (
    "https://ftp.ibge.gov.br/"
    "Cadastro_Nacional_de_Enderecos_para_Fins_Estatisticos/"
    "Censo_Demografico_2022/"
    "Arquivos_CNEFE/GeoJSON/UF_20240910/"
    "qg_810_endereco_UF35.json.zip"
)

ZIP_PATH = SOURCE_DIR / "cnefe_sp_2022.zip"

def download_file():
    if ZIP_PATH.exists():
        print(f"File already exists: {ZIP_PATH}")
        print("Delete it manually if you want to download it again.")
        return

    print("Starting IBGE download...")
    print("This file is approximately 1.1 GB.")
    print("Please allow the download to finish.")

    response = requests.get(
        URL,
        stream=True,
        timeout=(30, 120)
    )
    response.raise_for_status()

    total_size = int(response.headers.get("content-length", 0))
    downloaded = 0

    with open(ZIP_PATH, "wb") as file:
        for chunk in response.iter_content(chunk_size=1024 * 1024):
            if chunk:
                file.write(chunk)
                downloaded += len(chunk)

                if total_size:
                    percent = downloaded / total_size * 100
                    print(
                        f"\rDownloaded: {percent:.1f}% "
                        f"({downloaded / (1024**3):.2f} GB)",
                        end=""
                    )

    print("\nDownload completed!")
    print(f"Saved to: {ZIP_PATH}")

if __name__ == "__main__":
    download_file()
