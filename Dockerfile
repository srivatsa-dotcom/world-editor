FROM python:3.12-slim
WORKDIR /app
COPY server.py login.html gazebo_world_editor.html ./
ENV GWE_HOST=0.0.0.0 GWE_PORT=8000 GWE_DATA=/data
VOLUME /data
EXPOSE 8000
CMD ["python3", "server.py"]
