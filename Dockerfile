FROM python:3.13-slim
COPY . /src
RUN pip install --no-cache-dir /src && rm -rf /src && useradd --uid 10001 frond
USER 10001
EXPOSE 8000
CMD ["python", "-m", "frond"]
