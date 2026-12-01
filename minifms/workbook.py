from .qimen import SourceError


def read_stable_xlsx(path):
    if path.suffix.lower() != ".xlsx":
        raise SourceError("数据源须为 .xlsx 文件")
    limit = 50 * 1024 * 1024
    initial = path.stat()
    if initial.st_size > limit:
        raise SourceError("工作簿超过 50 MB")
    with path.open("rb") as stream:
        content = stream.read(limit + 1)
    final = path.stat()
    if len(content) != initial.st_size or final.st_mtime_ns != initial.st_mtime_ns:
        raise SourceError("工作簿正在保存，程序会重试")
    return content
