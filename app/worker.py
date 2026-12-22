"""Worker em background do kura (espelhado em portal.gestao/app/worker.py).

Rotinas executadas periodicamente:
  1. Marca parcelas vencidas (due_date < hoje) com status TO_RECEIVE/PARTIAL como OVERDUE.
  2. Gancho preparado para processar `alert_queue` (Motor de Alertas futuro — Seção 4.8).
"""
from __future__ import annotations

import time
from . import config, db


def atualizar_parcelas_atrasadas(banco: str) -> int:
    """Atualiza parcelas conforme o método:
      - DEPOSIT com due_date <= hoje -> PAID (Aprovado automaticamente)
      - DUPLICATE (e demais) com due_date < hoje -> OVERDUE (Atrasado)
    """
    hoje = config.hoje()
    try:
        db.todos(
            banco,
            "UPDATE accounts_receivable SET paid_amount = amount, status = 'PAID' "
            "WHERE status = 'TO_RECEIVE' AND payment_method = 'DEPOSIT' AND due_date <= %s RETURNING id",
            (hoje,),
        )
    except Exception:
        pass
    rows = db.todos(
        banco,
        "UPDATE accounts_receivable SET status = 'OVERDUE' "
        "WHERE status IN ('TO_RECEIVE', 'PARTIAL') AND coalesce(payment_method, 'DUPLICATE') <> 'DEPOSIT' "
        "AND due_date < %s RETURNING id",
        (hoje,),
    )
    return len(rows)


def ciclo_unico() -> dict[str, int]:
    """Executa uma rodada completa de manutenção nos bancos configurados."""
    bancos: list[str] = []
    if config.PAPEL == 'no':
        bancos = [db.INSTANCIA_PADRAO]
    else:
        try:
            insts = db.todos(db.PLATAFORMA, 'SELECT banco FROM instancias WHERE ativo = TRUE')
            bancos = [r['banco'] for r in insts] or [db.INSTANCIA_PADRAO]
        except Exception:
            bancos = [db.INSTANCIA_PADRAO]

    total_overdue = 0
    for b in bancos:
        try:
            total_overdue += atualizar_parcelas_atrasadas(b)
        except Exception:
            pass
    return {'overdue_atualizadas': total_overdue}


def main() -> None:
    print('[kura-worker] iniciado')
    while True:
        res = ciclo_unico()
        if res['overdue_atualizadas']:
            print(f"[kura-worker] parcelas marcadas como OVERDUE: {res['overdue_atualizadas']}")
        time.sleep(300)


if __name__ == '__main__':
    main()
