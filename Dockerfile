FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY . .
RUN pip install --no-cache-dir -c constraints.txt . && useradd --create-home --uid 10001 radar && install -d -m 700 -o radar -g radar /app/data /app/reader
USER radar
ENTRYPOINT ["python", "-m", "apartment_radar"]
CMD ["collect"]
