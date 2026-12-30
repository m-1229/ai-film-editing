"""Install the optional OpenCV Zoo YOLOX detector with a pinned checksum."""
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from shutil import copyfileobj

URL = ("https://media.githubusercontent.com/media/opencv/opencv_zoo/main/"
       "models/object_detection_yolox/object_detection_yolox_2022nov.onnx")
DIGEST = "c5c2d13e59ae883e6af3b45daea64af4833a4951c92d116ec270d9ddbe998063"


def main():
    folder = Path(__file__).resolve().parents[1] / "models"
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder/"person_yolox.onnx"
    if dest.is_file() and hashlib.sha256(dest.read_bytes()).hexdigest() == DIGEST:
        return
    with TemporaryDirectory(dir=folder) as tmp:
        file = Path(tmp)/dest.name
        with urlopen(URL, timeout=90) as response, file.open("wb") as output:
            copyfileobj(response, output)
        if hashlib.sha256(file.read_bytes()).hexdigest() != DIGEST:
            raise ValueError("人体检测模型校验不符，未安装")
        file.replace(dest)


if __name__ == "__main__":
    main()
