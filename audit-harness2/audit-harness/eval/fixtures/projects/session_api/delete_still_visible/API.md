# 方案管理

## POST /sessions

请求体为 `{"title": string}`。成功返回 201 和 `{"id": number, "title": string}`。创建后可以用返回的 id 读到同一标题。

## GET /sessions/{id}

资源存在时返回 200 和 `{"id": number, "title": string}`。不存在时返回 404。

## PATCH /sessions/{id}

请求体为 `{"title": string}`。成功返回 200。之后读取同一 id，标题必须是新标题。

## DELETE /sessions/{id}

成功返回 200。之后读取同一 id 必须返回 404。
