FROM python:3.11-slim

WORKDIR /app

# 先拷贝依赖清单以利用 Docker 分层缓存
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 拷贝应用源码（.dockerignore 已排除 .env 与个人隐私目录）
COPY .streamlit/ ./.streamlit/
COPY src/ ./src/
COPY app.py ./app.py
COPY docs/ ./docs/
COPY vault/sample/ ./vault/sample/
COPY tracker/ ./tracker/

EXPOSE 8501

CMD ["streamlit", "run", "app.py", "--server.address=0.0.0.0", "--server.port=8501", "--server.headless=true"]
