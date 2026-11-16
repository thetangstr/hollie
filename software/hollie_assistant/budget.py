"""Durable, conservative application request reservations, in microdollars."""
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING
import os
from pathlib import Path
import sqlite3
import uuid


class BudgetError(RuntimeError):
    pass


class Budget:
    def __init__(self, path, monthly_limit_micro, input_per_million, output_per_million):
        try:
            self.input_rate = Decimal(input_per_million)
            self.output_rate = Decimal(output_per_million)
            if any(not r.is_finite() or r < 0 for r in (self.input_rate,self.output_rate)):
                raise ValueError()
        except (InvalidOperation, TypeError, ValueError):
            raise BudgetError('Verified finite model pricing is required.') from None
        if type(monthly_limit_micro) is not int or monthly_limit_micro <= 0:
            raise BudgetError('Invalid monthly budget.')
        self.limit = monthly_limit_micro
        self.path = Path(path)
        self.path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
        self.db = sqlite3.connect(self.path, timeout=5)
        os.chmod(self.path, 0o600)
        self.db.execute('CREATE TABLE IF NOT EXISTS charges (id TEXT PRIMARY KEY, month TEXT, amount INTEGER, pending INTEGER)')
        self.db.execute('CREATE TABLE IF NOT EXISTS flags (name TEXT PRIMARY KEY, value TEXT)')
        self.db.commit()

    def month(self): return datetime.now(timezone.utc).strftime('%Y-%m')

    def cost(self, prompt, output):
        if any(type(n) is not int or n < 0 for n in (prompt,output)): raise BudgetError('Invalid token counts.')
        return int((prompt*self.input_rate+output*self.output_rate).to_integral_value(rounding=ROUND_CEILING))

    def spent(self):
        return self.db.execute('SELECT COALESCE(SUM(amount),0) FROM charges WHERE month=?',(self.month(),)).fetchone()[0]

    def reserve(self, input_upper, output_max):
        amount = self.cost(input_upper,output_max)
        self.db.execute('BEGIN IMMEDIATE')
        try:
            if self.db.execute('SELECT 1 FROM flags WHERE name="blocked"').fetchone():
                raise BudgetError('Usage accounting needs review before further model requests.')
            if self.spent()+amount > self.limit: raise BudgetError('Monthly application budget reached.')
            token=uuid.uuid4().hex
            self.db.execute('INSERT INTO charges VALUES (?,?,?,1)',(token,self.month(),amount))
            self.db.commit()
            return token
        except BaseException:
            self.db.rollback()
            raise

    def reconcile(self, token, usage):
        row=self.db.execute('SELECT amount,pending FROM charges WHERE id=?',(token,)).fetchone()
        if not row or not row[1]: raise BudgetError('Unknown or already reconciled request.')
        try:
            actual=self.cost(usage['prompt_tokens'],usage['completion_tokens'])
            total=usage['total_tokens']
            if type(total) is not int or total != usage['prompt_tokens']+usage['completion_tokens']:
                raise BudgetError('Incomplete provider usage.')
        except (KeyError,TypeError,BudgetError):
            self.db.execute('INSERT OR REPLACE INTO flags VALUES ("blocked","missing usage")')
            self.db.commit()
            raise BudgetError('Usage missing; reservation retained and model requests blocked.') from None
        self.db.execute('UPDATE charges SET amount=?,pending=0 WHERE id=?',(actual,token))
        if actual > row[0]: self.db.execute('INSERT OR REPLACE INTO flags VALUES ("blocked","reservation exceeded")')
        self.db.commit()
        if actual > row[0]: raise BudgetError('Provider exceeded reservation; further requests blocked.')

    def block(self, reason):
        self.db.execute('INSERT OR REPLACE INTO flags VALUES ("blocked",?)',(reason,))
        self.db.commit()
