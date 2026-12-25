# SSE 内容生成

## GET /stream

成功时先发送 `{"type":"content","text":"hello"}`，再发送 `{"type":"done"}`。

## GET /stream?mode=fail

模型失败时只发送 `{"type":"error","text":"failed"}`，不能再发送成功结束事件。
