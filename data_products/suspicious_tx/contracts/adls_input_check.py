import io
import logging

import pyarrow.parquet as pq
from azure.identity import ClientSecretCredential
from azure.storage.filedatalake import DataLakeFileClient
from azure.storage.filedatalake import DataLakeServiceClient
from nxd.data_product.context import AzureDataLakeStorage
from nxd.data_product.context import VerifyResult
from nxd.data_product.context import VerifyResultEnum

_logger = logging.getLogger("contracts.adls_input_check")

_PARQUET_MAGIC = b"PAR1"
# A parquet file ends with the footer metadata, its length (4 bytes) and the magic bytes.
_TRAILER_SIZE = 8


def _parquet_row_count(file_client: DataLakeFileClient) -> int:
    """Return the row count recorded in the parquet footer.

    Only the footer is downloaded, so the row data is never held in memory.
    """
    size = file_client.get_file_properties().size
    if size < _TRAILER_SIZE:
        raise ValueError(f"not a parquet file: {size} bytes")

    trailer = file_client.download_file(offset=size - _TRAILER_SIZE, length=_TRAILER_SIZE).readall()
    if trailer[4:] != _PARQUET_MAGIC:
        raise ValueError("not a parquet file: missing trailing magic bytes")

    footer_size = int.from_bytes(trailer[:4], "little") + _TRAILER_SIZE
    if footer_size > size:
        raise ValueError(f"corrupt parquet file: footer of {footer_size} bytes in a {size} byte file")

    footer = file_client.download_file(offset=size - footer_size, length=footer_size).readall()
    return pq.read_metadata(io.BytesIO(footer)).num_rows


def verify(adls: AzureDataLakeStorage) -> VerifyResult:
    """Verify that the incoming ADLS input contains at least one record."""
    credentials = ClientSecretCredential(adls.tenant_id, adls.client_id, adls.client_secret)
    service_client = DataLakeServiceClient(f"https://{adls.account_name}.dfs.core.windows.net", credential=credentials)
    results = {}
    failed = False
    for model_name, model_path_info in adls.model_paths.items():
        path = model_path_info.path
        try:
            file_client = service_client.get_file_client(file_system=adls.container, file_path=path)
            row_count = _parquet_row_count(file_client)
            results[model_name] = {"path": path, "row_count": row_count}
            if row_count == 0:
                _logger.warning(f"Input model '{model_name}' contains no records")
                failed = True
        except Exception as e:
            _logger.error(f"Failed to read input model '{model_name}': {e}")
            results[model_name] = {"path": path, "error": str(e)}
            failed = True
    if failed:
        return VerifyResult(VerifyResultEnum.FAILED, {"results": results})
    return VerifyResult(VerifyResultEnum.PASS, {"results": results})
