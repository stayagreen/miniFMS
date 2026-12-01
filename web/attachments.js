async function uploadExpenseFiles(route, expense, kind, files, additionalHeaders = {}) {
  const saved = [], errors = [];
  for (const file of files) {
    try {
      if (!file.size || file.size > 20 * 1024 * 1024) throw new Error('单个文件须非空且不超过 20 MB');
      const query = new URLSearchParams({ expense, kind, name: file.name });
      const response = await fetch(`${route}?${query}`, {
        method: 'POST', headers: { ...additionalHeaders, 'Content-Type': 'application/octet-stream' }, body: file,
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || '上传失败');
      saved.push(result);
    } catch (error) {
      errors.push(`${file.name} · ${error.message}`);
    }
  }
  return { saved, errors };
}
