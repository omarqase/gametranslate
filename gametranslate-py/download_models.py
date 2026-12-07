from huggingface_hub import snapshot_download

for size in ("tiny.en", "base.en", "tiny"):
    snapshot_download(
        repo_id=f"Systran/faster-whisper-{size}",
        local_dir=f"models/{size}",
        allow_patterns=["*.json", "*.txt", "model.bin"],
    )
    print("downloaded", size)
