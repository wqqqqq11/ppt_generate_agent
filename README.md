# 项目启动与关闭

使用 Docker Compose 运行项目。启动前打开 Docker Desktop，确认 Linux 引擎已运行，并在项目根目录执行以下命令。

首次使用时，将 `.env.example` 复制为 `.env`，填写其中的数据库和 Redis 配置。

## 首次启动或修改代码后启动

```powershell
docker compose --env-file .env -f docker/compose.yaml --profile app up -d --build --wait
```

## 日常启动

```powershell
docker compose --env-file .env -f docker/compose.yaml --profile app up -d --wait
```

启动成功后，打开 [课件工作台](http://localhost:8000)。

## 关闭项目

```powershell
docker compose --env-file .env -f docker/compose.yaml --profile app down
```
