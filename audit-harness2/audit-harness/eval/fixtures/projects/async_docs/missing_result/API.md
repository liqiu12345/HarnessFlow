# 异步文档生成

## POST /jobs

请求体为 `{"prompt": string}`。返回 201 和任务标识。任务最终状态只能是 completed 或 failed。

## GET /jobs/{job_id}

返回 `job_id`、`status` 和 `result`。completed 必须带有与请求 prompt 相同的 result。failed 的 result 为空，且不能继续保持 running。结果不能属于其他任务。
