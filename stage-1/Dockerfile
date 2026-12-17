FROM python:3.12-slim
WORKDIR /app
COPY app.py /app/app.py
RUN mkdir -p /data
ENV DATA_FILE=/data/state.json
EXPOSE 8080
CMD ["python3", "/app/app.py"]
