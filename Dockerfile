# 使用精简版 Python 运行环境，后续相对路径都以 /app 为基准。
FROM python:3.12-slim
WORKDIR /app
# 先复制依赖清单并安装，修改业务代码时可复用依赖层缓存。
COPY requirements.txt .
RUN pip install --no-cache-dir --disable-pip-version-check -r requirements.txt
# HTTPX 请求本地模型，Argon2id 处理密码，email-validator 校验邮箱格式。
RUN pip install --no-cache-dir --disable-pip-version-check httpx==0.28.1 argon2-cffi==25.1.0 email-validator==2.3.0
# 允许编号为 10001 的非特权用户写入数据库目录，后续以该用户启动服务。
RUN mkdir /data && chown 10001:10001 /data
USER 10001
# 复制后端、测试、知识卡片和页面文件。数据库独立挂载在 /data。
COPY *.py *.json ./
COPY nutrition/ nutrition/
COPY static/ static/
# 由 Uvicorn 加载 main.py 的 app 实例。这里的 8000 是容器内部端口。
CMD ["uvicorn","main:app","--host","0.0.0.0","--port","8000"]
