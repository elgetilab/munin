FROM python:3.12.15-slim
WORKDIR /app
COPY requirements.txt constraints.txt ./
RUN pip install --no-cache-dir -r requirements.txt -c constraints.txt
COPY main.py models.py api_access.py backend_failover.py host_login.py host_page.py munin_code.py own_model.py product.py user_blocks.py munin_code_raven.txt ./
# This machine only, unless the setting says otherwise (.env.example).
CMD ["sh", "-c", "exec uvicorn main:app --host \"${MUNIN_GATEWAY_LISTEN:-127.0.0.1}\" --port 8070"]
