FROM python:3.12-slim

# git is needed to install kgg-core from GitHub
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*

# Show log output immediately
ENV PYTHONUNBUFFERED=1

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .

EXPOSE 8000
# shortcut: runs Django's development server, switch to gunicorn before the institute deploys it.
# Use one worker with several threads: every process has its own history in memory.
CMD ["sh", "-c", "python manage.py migrate && exec python manage.py runserver 0.0.0.0:8000"]
