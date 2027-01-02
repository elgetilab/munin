FROM python:3.12.15-slim
WORKDIR /app
COPY requirements.txt constraints.txt ./
RUN pip install --no-cache-dir -r requirements.txt -c constraints.txt
COPY main.py models.py api_access.py backend_failover.py host_login.py host_page.py munin_code.py product.py user_blocks.py munin_code_raven.txt ./
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8070"]
