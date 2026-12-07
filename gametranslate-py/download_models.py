from huggingface_hub import snapshot_download

for size in ("tiny.en", "base.en", "tiny"):
    snapshot_download(
        repo_id=f"Systran/faster-whisper-{size}",
        local_dir=f"models/{size}",
        allow_patterns=["*.json", "*.txt", "model.bin"],
    )
    print("downloaded", size)

# Vosk (وضع لحظي)
import os, shutil, urllib.request, zipfile

url = "https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip"
urllib.request.urlretrieve(url, "vosk.zip")
with zipfile.ZipFile("vosk.zip") as z:
    z.extractall("models/_vosk_tmp")
shutil.move("models/_vosk_tmp/vosk-model-small-en-us-0.15", "models/vosk")
shutil.rmtree("models/_vosk_tmp")
os.remove("vosk.zip")
print("downloaded vosk")
# Sherpa-ONNX streaming Zipformer (default recognizer)
snapshot_download(
    repo_id="csukuangfj/sherpa-onnx-streaming-zipformer-en-2023-06-26",
    local_dir="models/sherpa-zipformer-en",
    allow_patterns=[
        "encoder-epoch-99-avg-1-chunk-16-left-128.int8.onnx",
        "decoder-epoch-99-avg-1-chunk-16-left-128.int8.onnx",
        "joiner-epoch-99-avg-1-chunk-16-left-128.int8.onnx",
        "tokens.txt",
    ],
)
print("downloaded sherpa zipformer")
