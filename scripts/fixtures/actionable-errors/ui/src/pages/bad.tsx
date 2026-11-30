// Every violation carries `// expect: <rule>` on the line the checker reports.
export async function empty() {
  try {
    await save();
  } catch {} // expect: empty-catch
  try {
    await save();
  } catch (e) { // expect: empty-catch
    // ignore
  }
  save().catch(() => {}); // expect: empty-catch
  save().catch((_) => undefined); // expect: empty-catch
}

export async function opaque() {
  try {
    await save();
  } catch (e) { // expect: opaque-catch
    setFailed(true);
  }
  try {
    await save();
  } catch { // expect: opaque-catch
    setError('Failed to save');
    return;
  }
  save().catch((err) => { // expect: opaque-catch
    setStatus(`failed`);
  });
}

export async function stringified() {
  try {
    await save();
  } catch (err) {
    setMessage(String(err)); // expect: string-err
    setDetail(`Could not save: ${err}`); // expect: string-err
    log(String(error)); // expect: string-err
  }
}

export async function toastOnly() {
  try {
    await save();
  } catch (e) { // expect: toast-only
    toast.error('Could not save');
  }
  try {
    await save();
  } catch (e) { // expect: toast-only
    showToast(`Failed: ${e.message}`);
    notify('again');
  }
  save().catch(() => { // expect: toast-only
    addToast({ kind: 'error', text: 'no' });
  });
}
