FROM python:3.11-slim
RUN apt-get update && apt-get install -y ffmpeg fonts-dejavu-core fontconfig && fc-cache -f && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install flask pillow requests python-dotenv
COPY .github/scripts/render.py render.py
COPY render_server.py .
EXPOSE 8080
CMD ["python", "render_server.py"]
