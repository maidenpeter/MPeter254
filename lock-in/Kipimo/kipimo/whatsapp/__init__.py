"""WhatsApp handoff layer: move captured leads onto WhatsApp and get the agent on them fast.

Pieces:
  config.py     settings from environment variables
  phone.py      Kenyan number normalisation
  client.py     WhatsApp Cloud API client (HTTP or dry-run transport)
  templates.py  message templates: definitions to submit to Meta, payload builders
  sequence.py   WhatsAppChannel (plugs into leads.handoff) and the scheduled steps
  webhook.py    signed webhook: agent button taps, lead replies, STOP, delivery status
"""
