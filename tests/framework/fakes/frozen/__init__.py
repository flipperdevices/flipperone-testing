"""Frozen contract of the Phase 3 pins: the parts of the fakes that give a pin its meaning.

Each file here is hashed whole by every pin module that relies on it, and those modules
import the frozen objects from these files directly. Adapters (the other modules of
tests/framework/fakes) import from this package, never the other way round, and never
assign to its names; guard.py checks at the start and end of every pin module that each
frozen module still holds exactly what its file defines. Frozen files define no classes.
Changing a file here fails the pins until their digest tables change too, which for the
rest of the milestone is an owner decision.
"""
