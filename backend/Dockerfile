FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    g++ \
    cmake \
    libpq-dev \
    ffmpeg \
    chromium \
    fonts-liberation \
    libasound2 \
    libatk-bridge2.0-0 \
    libatk1.0-0 \
    libatspi2.0-0 \
    libcups2 \
    libdrm2 \
    libgtk-3-0 \
    libnspr4 \
    libnss3 \
    libxcomposite1 \
    libxdamage1 \
    libxfixes3 \
    libxkbcommon0 \
    libxrandr2 \
    && rm -rf /var/lib/apt/lists/*

RUN apt-get update && apt-get install -y --no-install-recommends wget && \
    wget -q https://developer.download.nvidia.com/compute/cuda/repos/debian12/x86_64/cuda-keyring_1.1-1_all.deb && \
    dpkg -i cuda-keyring_1.1-1_all.deb && \
    rm cuda-keyring_1.1-1_all.deb && \
    rm -rf /var/lib/apt/lists/*

RUN apt-get update && apt-get install -y --no-install-recommends \
    cuda-compiler-12-6 \
    cuda-libraries-dev-12-6 \
    && rm -rf /var/lib/apt/lists/*

RUN ln -sf /usr/local/cuda/lib64/stubs/libcuda.so /usr/local/cuda/lib64/stubs/libcuda.so.1

RUN pip install --no-cache-dir bcrypt==4.0.1

# Pascal (P6000, sm_61): cu124 wheels still ship sm_60 kernels; cu128 builds dropped Pascal — do not move torch to cu128
RUN pip install --no-cache-dir torch==2.6.0 torchaudio==2.6.0 torchvision==0.21.0 --index-url https://download.pytorch.org/whl/cu124

# Voice engine packages (rarely change — cached layer)
COPY requirements-base.txt .
RUN pip install --no-cache-dir -r requirements-base.txt \
    && pip uninstall -y onnxruntime onnxruntime-gpu \
    && pip install --no-cache-dir "onnxruntime-gpu[cuda,cudnn]==1.26.0"
RUN python -c "import onnxruntime; assert 'CUDAExecutionProvider' in onnxruntime.get_available_providers(), 'ONNX GPU missing!'"

ENV CMAKE_ARGS="-DGGML_CUDA=on -DCMAKE_CUDA_ARCHITECTURES=61;75;80;86;89;90 -DCMAKE_EXE_LINKER_FLAGS=-Wl,-rpath-link,/usr/local/cuda/lib64/stubs"
ENV FORCE_CMAKE=1
ENV PATH="/usr/local/cuda/bin:${PATH}"

RUN pip install --no-cache-dir --no-binary llama-cpp-python llama-cpp-python==0.3.22

# Core app packages (changes invalidate only this layer)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN python -c "import re, numpy, onnxruntime; pin = re.search(r'^numpy==(\S+)', open('requirements-base.txt').read(), re.M).group(1); assert numpy.__version__ == pin, f'numpy swapped to {numpy.__version__} (pinned {pin}) by app deps'; assert 'CUDAExecutionProvider' in onnxruntime.get_available_providers(), 'ONNX GPU missing after app deps!'"
# cuDNN must stay on torch's pin: onnxruntime-gpu[cudnn] would accept 9.2x, whose SNAC convs fail on Pascal sm_61
RUN python -c "from importlib.metadata import requires, version; pin = next(r.split('==')[1].split(';')[0].strip() for r in requires('torch') if r.startswith('nvidia-cudnn-cu12')); got = version('nvidia-cudnn-cu12'); assert got == pin, 'cuDNN swapped to ' + got + ' (torch pins ' + pin + ')'"

COPY . .

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=300s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/api/health', timeout=4)" || exit 1

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
