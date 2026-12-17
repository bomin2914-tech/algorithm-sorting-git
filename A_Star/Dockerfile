# ==============================================================================
# Google Cloud Run 배포용 Dockerfile (A_Star 네비게이션 도로망 MST 백엔드)
# Base Image: Python 3.11 Slim
# ==============================================================================
FROM python:3.11-slim

# 표준 출력 버퍼링 방지, 바이트코드(.pyc) 미생성, Cloud Run 기본 포트 설정
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=8080

WORKDIR /app

# 의존성 파일 우선 복사 및 설치 (Docker 레이어 캐시 최적화)
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# 애플리케이션 소스 복사 (.dockerignore로 .env 및 캐시 파일 제외)
COPY main.py .

EXPOSE 8080

# Cloud Run 권장 실행 명령어 (환경 변수 PORT 반영 및 PID 1 시그널 전달)
CMD ["sh", "-c", "exec uvicorn main:app --host 0.0.0.0 --port ${PORT}"]
