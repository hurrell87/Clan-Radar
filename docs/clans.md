# Clans

> [!NOTE]
> Clans are in test builds only (0.9.9b), not in a release yet.

A clan is a group of people who see each other on the map. It can be part of your family, or include people from other
homes that have their own Home Assistant, like grandparents or cousins. Your home stays as it is: the map shows a clan
only when you pick it above the People list.

## Start a clan

1. Open the map, tap **⋮** → **Clans** → **New clan**, and give it a name.
2. You're in it. Admins can add anyone in the home. Everyone else adds and removes only themselves.
3. A kid can join, but other homes see them only after an admin taps **Allow** next to them.

## Invite another home

1. In the clan, tap **Invite someone from another home**. Send them the **Invite link**. It works once, for 24 hours.
2. They open Clan Radar in their own Home Assistant, tap **⋮** → **Clans** → **Join with a link**, paste the whole
   link and tap **Join**.
3. Each home sees the other's people on the map within a few seconds. Until then the clan says **Connecting to the other home…**

Kids can't invite another home: an adult in the clan or an admin can.

Both homes need the same version of Clan Radar. If they don't, joining says **The other home has a different version of
Clan Radar**. Update both, then use a new invite.

## More than two homes

Homes can link to each other any way they like. Grandma can invite both of her children's homes, and those two homes can
also link to each other. Everyone in the clan sees everyone else once, however the homes are linked.

Each home signs the list of its own people. Other homes pass that list on but can't change it. So a home in the middle
can't add someone, move someone or hide them.

## Who sees what

- People from another home are seen only by logins whose own person is in that clan. The rest of your home, and admins
  who aren't in the clan, don't see where they are.
- Their trips are off until an admin allows them: tap the login → **Permissions** → **Also trips of people from other
  homes in their clans**.
- Another home only gets your history from when it joined, plus where each person is now. Older trips stay home.
- People from other homes are never Home Assistant entities, so automations and other logins can't read them.

## When a home goes quiet

A home's Home Assistant tells the others it's there every few minutes, even when nobody is moving. A home goes quiet when
that stops: its Home Assistant is off, or its internet is down. Someone sitting still, or a phone without signal, doesn't
count.

If nothing comes from a home for 30 minutes, its people stay where they were last seen and show as out of reach. After 30
days the home is removed from the clan, with its people's history. When its Home Assistant is back, its people come back
by themselves.

## Limits

- Up to 20 homes in one clan, however they're linked.
- Up to 30 people from one home in one clan.
- Up to 20 clans per home.

## This home's name

Other homes see your home's name next to your people. It's your Home Assistant's name until an admin changes it: ⋮ →
**Clans** → **This home in clans**. Leave it empty to go back to Home Assistant's name.

## Leaving

- **Leave:** you're out of the clan, and other homes delete what they had of you, history too.
- **Remove their home:** an admin, whoever started the clan, or whoever invited that home can remove it. Its people and their
  history are deleted here.
- **Delete clan:** your home leaves the clan and tells the others. The clan carries on between the other homes.

When the last person in your home leaves a clan, your home leaves it too.

## Updating from an earlier test build

Clans made with 0.9.9b1 to b5 are deleted when you update to 0.9.9b6: they can't talk to the new version. Make the clan
again and send new invites.
