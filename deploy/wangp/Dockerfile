# Build with the staged (not repository) context only.
FROM docker.io/pytorch/pytorch:2.7.1-cuda12.6-cudnn9-runtime@sha256:2b59b1b91885677814f78be1f8df48a25d5dc952eb6580eaecfefca510f9afd3 AS deps
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PYTHONDONTWRITEBYTECODE=1
COPY requirements.in constraints-cu126.txt /opt/b1/
RUN python -m pip install --timeout 100 --retries 4 --no-cache-dir -r /opt/b1/requirements.in -c /opt/b1/constraints-cu126.txt && \
    python -m pip check && \
    python -c "import torch; assert torch.__version__.split('+')[0] == '2.7.1' and torch.version.cuda == '12.6'"
# Keep WanGP's FFmpeg invocation on the bundled static build.
RUN ln -s "$(python -c 'import imageio_ffmpeg;print(imageio_ffmpeg.get_ffmpeg_exe())')" /usr/local/bin/ffmpeg

FROM deps AS offline
# shared.api.init checks both; never let upstream bootstrap FFmpeg at runtime.
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends ffmpeg && \
    apt-get clean && ffprobe -version && ffmpeg -version
LABEL org.opencontainers.image.source="https://github.com/deepbeepmeep/WanGP" \
      org.opencontainers.image.revision="57dacc42903f0e7e7bff46c771edf6f232d5a801"
COPY WanGP.tar.gz /opt/b1/
RUN cd /opt/b1 && echo 'ef089c84d6efbe0e5b024388e82bed0c1b1b5e9a7bd0225ff6e8186144ad3cbb  WanGP.tar.gz' | sha256sum -c - && \
    mkdir /opt/WanGP && tar -xzf WanGP.tar.gz --no-same-owner -C /opt/WanGP
COPY tokenizer/ /opt/b1/tokenizer/
COPY tokenizer.sha256 /opt/b1/
RUN cd /opt/b1 && sha256sum -c tokenizer.sha256
COPY video-weights.json render.py worker.py /opt/b1/
ENV HOME=/tmp HF_HOME=/tmp/hf HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1 \
    GRADIO_ANALYTICS_ENABLED=False GRADIO_TEMP_DIR=/tmp/gradio PYTHONUNBUFFERED=1 \
    NVIDIA_DRIVER_CAPABILITIES=compute,utility TORCH_CUDA_ARCH_LIST=6.1 OMP_NUM_THREADS=8 MKL_NUM_THREADS=8
WORKDIR /tmp
USER 999:999
CMD ["python", "-B", "/opt/b1/worker.py"]
