"""A key that a service refused before its time: renewed at once, and only a person is asked when that fails."""
import time

from forge.service.logins import Logins
from tests.test_service import Case
from tests.test_service_logins import HOUR, Service, claude
from tests.service import world


class Doubted(Case):
    MORE = '[logins]\nclaude = "@/login.json"\n'

    def more(self):
        return '\n' + self.MORE.replace('@', str(self.root))

    def setUp(self):
        super().setUp()
        self.service = Service(claude, time.time() + 8 * HOUR)

    def begin(self):
        """Forge with a real keeper of sign-ins; only the service of the model is invented."""
        make = world.make
        def with_logins(plan, docker):
            forge = make(plan, docker)
            logins = Logins(forge.settings, app=None)
            logins.keepers['claude'].save(claude(1, time.time() + 8 * HOUR))
            logins.github, logins.app = forge.logins.github, None
            from forge.service.service import Renewing
            forge.logins = logins
            forge.renewing = {'claude': Renewing(forge, logins.keepers['claude'])}
            logins.keepers['claude'].renew = self.service
            forge.parts += forge.renewing.values()
            return forge
        import tests.test_service as t
        t.make, old = with_logins, t.make
        self.addCleanup(setattr, t, 'make', old)
        self.start()

    def state(self):
        return self.db.value("SELECT state FROM model WHERE name = 'claude'")

    def test_it_is_renewed_and_work_goes_on(self):
        self.begin()
        self.forge.doubt('claude')
        self.until(lambda: self.service.uses == ['invented-code-to-renew-1'] and not self.forge.logins.doubted)
        self.assertEqual(self.state(), 'ok')

    def test_when_that_is_refused_a_person_signs_in_again(self):
        self.begin()
        self.service.n = 5
        self.forge.doubt('claude')
        self.until(lambda: self.state() == 'signed out')
        time.sleep(1)
        self.assertEqual(len(self.service.uses), 1)            # a dead one is not tried again and again
        self.forge.logins.keepers['claude'].save(claude(5, time.time() + 8 * HOUR))
        self.forge.renewing['claude'].poke()
        self.until(lambda: self.state() == 'ok')


del Case
