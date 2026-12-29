FROM zhangxu5613/mdcx:c983190
USER root
RUN apt-get update && apt-get install -y --no-install-recommends chromium ffmpeg && \
    mkdir -p /opt/google/chrome && ln -s /usr/bin/chromium /opt/google/chrome/chrome && \
    rm -rf /var/lib/apt/lists/*
USER 1000:1001
