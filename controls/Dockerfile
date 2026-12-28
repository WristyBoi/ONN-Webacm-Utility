FROM python:3.12-alpine
RUN apk add --no-cache v4l-utils
COPY server.py /server.py
CMD ["python", "-u", "/server.py"]
