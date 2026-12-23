FROM python:3.13-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core fonts-liberation \
    libreoffice-writer libreoffice-calc libreoffice-impress \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
ARG TRANSLATOR_WITH_CT2=0
COPY requirements-ct2.txt .
RUN pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch==2.15.0 \
    && if [ "$TRANSLATOR_WITH_CT2" = 1 ]; then pip install --no-cache-dir -r requirements-ct2.txt; \
       else pip install --no-cache-dir -r requirements.txt; fi
COPY app.py translation.py technical_text.py technical-glossary.json document_translation.py docx_styles.py legal_forms.py fixed_pdf.py pdf_converter.py page_tools.py anonymizer_service.py index.html converter.html anonymize.html ui.css ./
ENV HOME=/tmp TRANSLATOR_MODEL=/models/kazrush HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 \
    PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER 10001:10001
EXPOSE 8092
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8092", "--workers", "1"]
