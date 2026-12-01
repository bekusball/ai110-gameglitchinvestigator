FROM python:3.12-slim
RUN python -m pip install --no-cache-dir \
    streamlit==1.60.0 altair==4.2.2 pytest==9.2.0
COPY ggi_pytest_evidence.py /usr/local/lib/python3.12/site-packages/
WORKDIR /candidate
USER 65532:65532
