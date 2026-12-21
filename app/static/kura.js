/* kura.js — Utilitários de UI (Modal de Exclusão com Aprovação 2FA) */
(function () {
  const modal = document.getElementById('modal-exclusao-2fa');
  const form = document.getElementById('form-exclusao-2fa');
  const selectSA = document.getElementById('exc-super-admin');
  const desc = document.getElementById('exc-descricao');
  const volta = document.getElementById('exc-volta');
  const btnCancelar = document.getElementById('exc-cancelar');

  if (btnCancelar && modal) {
    btnCancelar.addEventListener('click', () => modal.close());
  }

  window.abrirExclusao2FA = async function ({ tabela, id, rotulo, redirect }) {
    if (!modal || !form) return;
    form.action = `/exclusao/${encodeURIComponent(tabela)}/${encodeURIComponent(id)}`;
    if (desc) desc.textContent = `Você está prestes a excluir ${rotulo || ('registro #' + id)} (Soft Delete auditado).`;
    if (volta) volta.value = redirect || window.location.pathname;

    if (selectSA) {
      selectSA.innerHTML = '<option value="">Carregando Super Admins...</option>';
      try {
        const res = await fetch('/exclusao/super-admins', { credentials: 'same-origin' });
        const data = await res.json();
        const lista = data.super_admins || [];
        if (!lista.length) {
          selectSA.innerHTML = '<option value="">Nenhum SUPER_ADMIN com 2FA ativo</option>';
        } else {
          selectSA.innerHTML = lista
            .map((sa) => `<option value="${sa.id}">${sa.name} (${sa.email})</option>`)
            .join('');
        }
      } catch (_e) {
        selectSA.innerHTML = '<option value="">Erro ao carregar lista</option>';
      }
    }
    modal.showModal();
  };
})();
