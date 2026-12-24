FROM facefusion/facefusion@sha256:32e79b5eb3533aa83153b4f498f1e9096608dd6860e0354c0f60682559305f2b

LABEL org.opencontainers.image.title="B1 managed FaceFusion worker" \
      org.opencontainers.image.description="Scheduler-gated FaceFusion 3.8.3 CUDA runtime for the B1 P40 worker" \
      org.opencontainers.image.source="https://github.com/facefusion/facefusion-docker" \
      org.opencontainers.image.version="3.8.3" \
      org.opencontainers.image.revision="502497c21b2d1d1e7b5dd8e1f71bdab03fb8d0be" \
      b1.runtime.name="lan-facefusion-worker" \
      b1.facefusion.commit="435521dca8f98dee15fe67abadea6fc4a579f095" \
      b1.facefusion.content-analysis="disabled" \
      b1.facefusion.nsfw-filter="disabled" \
      b1.upstream.image.digest="sha256:32e79b5eb3533aa83153b4f498f1e9096608dd6860e0354c0f60682559305f2b"

ENV NVIDIA_VISIBLE_DEVICES=all \
    NVIDIA_DRIVER_CAPABILITIES=compute,utility \
    GRADIO_ANALYTICS_ENABLED=False \
    PYTHONUNBUFFERED=1

COPY b1-facefusion-supervisor.py /usr/local/libexec/b1-facefusion-supervisor.py
COPY --chmod=0444 b1_media.py /usr/local/libexec/b1_media.py
COPY library-link.patch /tmp/library-link.patch
COPY entrypoint.sh /usr/local/bin/b1-facefusion-entrypoint
COPY facefusion-runtime.patch /tmp/facefusion-runtime.patch
COPY --chmod=0444 b1_render.py /facefusion/facefusion/b1_render.py
COPY render-progress.patch /tmp/render-progress.patch
COPY reader-limits.patch /tmp/reader-limits.patch
COPY content_analyser_disabled.py /tmp/content_analyser.py

RUN patch --batch --forward --fuzz=0 -d /facefusion -p1 < /tmp/facefusion-runtime.patch \
    && patch --batch --forward --fuzz=0 -d /facefusion -p1 < /tmp/render-progress.patch \
    && patch --batch --forward --fuzz=0 -d /facefusion -p1 < /tmp/library-link.patch \
    && patch --batch --forward --fuzz=0 -d /facefusion -p1 < /tmp/reader-limits.patch \
    && install -o root -g root -m 0444 /tmp/content_analyser.py /facefusion/facefusion/content_analyser.py \
    && rm -f /tmp/facefusion-runtime.patch /tmp/content_analyser.py \
    && chmod 0755 /usr/local/bin/b1-facefusion-entrypoint /usr/local/libexec/b1-facefusion-supervisor.py \
    && chown root:root /usr/local/bin/b1-facefusion-entrypoint /usr/local/libexec/b1-facefusion-supervisor.py \
    && chmod -R a-w /facefusion

WORKDIR /facefusion
EXPOSE 7860 8090
ENTRYPOINT ["/usr/local/bin/b1-facefusion-entrypoint"]
