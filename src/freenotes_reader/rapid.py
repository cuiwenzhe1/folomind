"""Optional offline CPU recognizer. Models are part of the pinned wheel."""
from functools import lru_cache
from hashlib import sha256
from importlib import metadata, util
from pathlib import Path

from .wire import require

VERSION = '1.4.4'
MODELS = {
    'det': ('ch_PP-OCRv4_det_infer.onnx','d2a7720d45a54257208b1e13e36a8479894cb74155a5efe29462512d42f49da9'),
    'rec': ('ch_PP-OCRv4_rec_infer.onnx','48fc40f24f6d2a207a2b1091d3437eb3cc3eb6b676dc3ef9c37384005483683b'),
    'cls': ('ch_ppocr_mobile_v2.0_cls_infer.onnx','e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c'),
}


def available():
    return all(util.find_spec(n) for n in ('rapidocr_onnxruntime','onnxruntime','cv2'))


@lru_cache(maxsize=1)
def engine_key():
    return ('rapid-cpu-v1',metadata.version('rapidocr-onnxruntime'),
            metadata.version('onnxruntime'),tuple(MODELS.values()))


def models(directory):
    paths = {}
    for kind,(name,expected) in MODELS.items():
        path = directory/name
        require(path.is_file() and path.stat().st_size<=32*1024*1024
                and sha256(path.read_bytes()).hexdigest()==expected,'OCR 模型校验失败')
        paths[kind+'_model_path'] = str(path)
    return paths


@lru_cache(maxsize=1)
def engine():
    require(engine_key()[1]==VERSION,'请安装匹配的 OCR 依赖')
    import rapidocr_onnxruntime as pkg
    paths = models(Path(pkg.__file__).parent/'models')
    return pkg.RapidOCR(intra_op_num_threads=2,inter_op_num_threads=1,**paths)


def normalize(rows, width, height):
    for points,text,_score in rows[:500]:
        xs,ys = zip(*points)
        left,right = max(0,min(xs)),min(width,max(xs))
        top,bottom = max(0,min(ys)),min(height,max(ys))
        if right>left and bottom>top and text.strip():
            yield [float(left/width),float(1-bottom/height),float((bottom-top)/height),
                   text[:240],float((right-left)/width)]


def recognize_png(data):
    from io import BytesIO
    from PIL import Image
    with Image.open(BytesIO(data)) as image:
        w,h = image.size
        require(image.format=='PNG' and w*h<=16000000,'OCR 图像过大或格式异常')
    try:
        rows,_ = engine()(data)
        return list(normalize(rows or [],w,h))
    except Exception as exc:
        raise RuntimeError('本地 OCR 未完成，请检查可选依赖、模型摘要和系统运行库') from exc
