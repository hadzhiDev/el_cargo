class BotDatabaseRouter:
    """
    Sends cargo.BotUser to the bot's own SQLite file (DATABASES['bot'] = bot/users.db)
    and everything else to the default database. Migrations never run on the bot database.
    """

    bot_db = 'bot'

    def _is_bot_model(self, model):
        return model._meta.app_label == 'cargo' and model._meta.model_name == 'botuser'

    def db_for_read(self, model, **hints):
        return self.bot_db if self._is_bot_model(model) else None

    def db_for_write(self, model, **hints):
        return self.bot_db if self._is_bot_model(model) else None

    def allow_relation(self, obj1, obj2, **hints):
        # no foreign keys between the two databases
        if self._is_bot_model(type(obj1)) or self._is_bot_model(type(obj2)):
            return self._is_bot_model(type(obj1)) and self._is_bot_model(type(obj2))
        return None

    def allow_migrate(self, db, app_label, model_name=None, **hints):
        if db == self.bot_db:
            return False
        if app_label == 'cargo' and model_name == 'botuser':
            return False
        return None
