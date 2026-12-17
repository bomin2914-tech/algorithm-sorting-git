# A_Star 네비게이션 도로망 최소 비용 연결(MST) 백엔드 서버

주요 거점(교차로·지점)들을 최소 비용으로 연결하는 네비게이션 도로망 탐색 과정을 단계별 스냅샷 및 `key` 히스토그램 데이터로 제공하는 FastAPI 서버입니다.

## 포함 파일
- `main.py`: 프림(Prim) 기반 MST 단계별 탐색 API, Pydantic 입력 검증, CORS 설정
- `requirements.txt`: Python 의존성 (`fastapi`, `uvicorn[standard]`, `pydantic`)
- `Dockerfile`: Google Cloud Run 배포용 컨테이너 이미지 설정
- `.dockerignore` / `.gitignore`: `.env`, `__pycache__/`, 가상환경 등 민감·불필요 파일 제외

## API 엔드포인트
- `GET /health`: 서버 상태 확인
- `POST /api/mst/trace`: 거점·간선·출발 거점을 받아 단계별 MST 스냅샷, 히스토그램 배열(`key_array`), 실행 시간(`elapsed_ms`), 복잡도 진행률(`O(E log V)` / `O(V^2)`) 반환

## 로컬 실행 및 Cloud Run 배포
```bash
pip install -r requirements.txt
uvicorn main:app --host 0.0.0.0 --port 8080
```
```bash
gcloud run deploy a-star-mst-backend --source . --region us-central1 --allow-unauthenticated
```
