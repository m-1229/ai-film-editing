"""Install the optional offline CLIP encoders used by backend.semantic."""
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

from huggingface_hub import hf_hub_download


def main():
    folder = Path(__file__).resolve().parents[1] / "models" / "clip"
    folder.mkdir(parents=True, exist_ok=True)
    files = {
        "vision.onnx": "onnx/vision_model_quantized.onnx",
        "text.onnx": "onnx/text_model_quantized.onnx",
        "tokenizer.json": "tokenizer.json",
    }
    with TemporaryDirectory(dir=folder) as staging:
        for name, remote in files.items():
            src = hf_hub_download("Xenova/clip-vit-base-patch32", remote)
            copyfile(src, Path(staging) / name)
        for name in files:
            (Path(staging) / name).replace(folder / name)
    print(f"语义模型已安装到 {folder}")


if __name__ == "__main__":
    main()
