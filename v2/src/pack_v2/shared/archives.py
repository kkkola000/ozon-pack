import io
import zipfile
from pathlib import PurePosixPath

from .errors import DomainError


def zip_files(entries):
    output, total, seen = io.BytesIO(), 0, set()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries:
            path = PurePosixPath(name)
            if name in seen or path.is_absolute() or ".." in path.parts or "\\" in name:
                raise DomainError("Некорректное имя файла в архиве")
            seen.add(name)
            total += len(data)
            if len(seen) > 100 or total > 64 * 1024 * 1024:
                raise DomainError("Архив превышает 100 файлов или 64 МиБ. Выберите меньше стикеров")
            archive.writestr(name, data)
    if not seen:
        raise DomainError("Нет готовых стикеров для архива")
    return output.getvalue()
