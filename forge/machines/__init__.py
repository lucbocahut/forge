"""The resource engine: who may start where, given what the machines and models have left.

allocate    the rules: facts, bookings and an ordered list of requests in; an answer for each request out
inventory   what a machine has and offers
usage       what a container really used
disk        removing the copies of finished work
power       how much power a machine has, and whether others build on it
models      what an answer says about a model's limit

`allocate` is pure: no clock, no network, no processes. It never starts or stops anything. The work engine writes every
decision, in one transaction with the session that uses it.
"""
