"""
HTTP 响应头辅助。

主要用于导出 ZIP 时设置 Content-Disposition，使中文文件名在各浏览器可下载。
"""

from urllib.parse import quote  # RFC 5987 百分号编码


def build_attachment_content_disposition(filename: str) -> str:
    """
    构建 attachment 的 Content-Disposition。

    - 纯 ASCII 文件名：filename="xxx.zip"
    - 含中文等非 ASCII：同时给 ASCII 回退名 + filename*=UTF-8''编码名
    """
    try:
        filename.encode("ascii")  # 能编码则走简单形式
    except UnicodeEncodeError:
        # 回退名给老客户端；扩展名尽量保留
        fallback = "delivery.zip"
        if "." in filename:
            ext = filename.rsplit(".", 1)[-1]
            if ext.isascii() and ext.isalnum():
                fallback = f"delivery.{ext}"
        encoded = quote(filename, safe="")
        return f'attachment; filename="{fallback}"; filename*=UTF-8\'\'{encoded}'
    return f'attachment; filename="{filename}"'
