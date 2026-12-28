from sqlalchemy import (Column, Integer, BigInteger, String, DateTime, Text, ForeignKey,
                        Table, Boolean, Index, LargeBinary, Float)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from datetime import datetime

from app.database import Base


# Who is in a photo. See the `Person` model below for why this is a table
# of its own rather than a tag whose name happens to be somebody's name.
#
# `appears_at` is where in the picture, as four floats in 0..1 - fractions of
# the width and height, NEVER pixels. A stored pixel box is wrong the moment
# anything is re-encoded or a thumbnail is drawn, and it cannot be compared
# between an original and a copy. Nullable, because "she is in this photo" is a
# fact worth recording long before anybody has drawn a box round her, and a
# schema that demands the box first is a schema nobody fills in.
meme_person = Table(
    'meme_person',
    Base.metadata,
    Column('meme_id', Integer, ForeignKey('memes.id'), primary_key=True),
    Column('person_id', Integer, ForeignKey('people.id'), primary_key=True),
    Column('x', Integer, nullable=True),
    Column('y', Integer, nullable=True),
    Column('w', Integer, nullable=True),
    Column('h', Integer, nullable=True),
    # WHO SAID SO. The same guard `text_source` gives the caption: a machine
    # may write over a machine, nothing writes over a person. Face detection
    # is not in this release and this column is why it can arrive later
    # without a migration that has to guess which rows a person confirmed.
    Column('source', String(16), nullable=False, server_default='human'),
    Column('created_at', DateTime(timezone=True), server_default=func.now()),
)


class User(Base):
    __tablename__ = "users"
    
    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(50), unique=True, index=True, nullable=False)
    email = Column(String(100), unique=True, index=True, nullable=False)
    is_active = Column(Boolean, default=True)
    role = Column(String(20), default="user", nullable=False)  # "admin" or "user"
    # The one account nobody is: `deleted`, which owns what a departed member
    # uploaded. A system account cannot sign in, cannot be edited, cannot be
    # deleted and is not offered as a target anywhere - it exists so that
    # deleting a person does not have to mean deleting the pictures they put in
    # the family's archive, and so that nothing downstream has to cope with a
    # NULL uploader. See app/api/admin.py `system_user()`.
    # `server_default` as well as `default`, and that is not belt and braces.
    # `default=` is applied by the ORM; the DDL that `create_all` writes has no
    # default at all, while `ensure_columns` adds the column to an EXISTING
    # database as `NOT NULL DEFAULT 0`. So a fresh install and an upgraded one
    # would have different tables, and a plain `INSERT INTO users (...)` that
    # works on one would fail on the other with "NOT NULL constraint failed".
    # Found by a test that inserts a user with raw SQL.
    is_system = Column(Boolean, default=False, server_default="0", nullable=False)

    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    # `hmc_sub` is the household handle HMC keys this account to (the `sub` of a valid
    # hm-access/1 token; app/api/auth.py `for_person`). Nullable and NOT unique at the database
    # level: SQLite's `ALTER TABLE ADD COLUMN` cannot add a UNIQUE constraint to an existing
    # table, and `for_person` looks a handle up before it creates one.
    hmc_sub = Column(String(64), nullable=True, index=True)
    # HMC's display name for the person, which need not be a valid `username`. NULL falls back
    # to `username` everywhere this is read.
    display_name = Column(String(120), nullable=True)
    # Relationships
    memes = relationship("Meme", back_populates="uploader")

    @property
    def is_admin(self):
        return self.role == "admin"


class Meme(Base):
    """One stored thing.

    Named `Meme` because that is what every row in this deployment is and
    renaming 278 references across 38 files - plus the FTS triggers, the
    `/api/memes` path and the frontend - is churn whose only risk is that it
    touches everything. It is its own later step, deliberately not bundled
    with a migration: bundling them means neither can be rolled back alone.
    The class holds ITEMS; `kind` says which.
    """

    __tablename__ = "memes"
    
    id = Column(Integer, primary_key=True, index=True)

    # WHAT THIS IS. Every row in a deployment carries the same value - a
    # deployment holds one kind (app/profiles.py) - so this is not a
    # discriminator for mixed rows. It exists because the federation contract
    # states an entity's kind, and a reader must not have to know which app
    # answered in order to understand the reply.
    #
    # Defaulted rather than nullable: an archive that predates this column is
    # a meme archive, and "nobody said" would be a third state meaning the
    # same thing as the first.
    kind = Column(String(20), nullable=False, server_default="meme", default="meme",
                  index=True)

    # WHAT ONLY THIS KIND HAS, as JSON. A painting's artist and medium, a
    # recipe's ingredients - declared per profile, not free-form.
    #
    # One column rather than sixty nullable ones, and not a table per kind
    # either: the few attributes that must be searched or filtered get SQLite
    # GENERATED columns over this and are indexed like anything else, so the
    # ordinary read stays a single row with no join. Verified on the shipped
    # SQLite rather than assumed - see tests/test_profiles.py.
    attrs = Column(Text, nullable=True)
    filename = Column(String(255), nullable=False)
    original_filename = Column(String(255), nullable=False)
    file_size = Column(Integer, nullable=False)
    mime_type = Column(String(50), nullable=False)
    width = Column(Integer, nullable=True)
    height = Column(Integer, nullable=True)
    
    # Content hash for deduplication (SHA256 of the FILE)
    content_hash = Column(String(64), nullable=False, index=True, unique=True)

    # WHERE THIS MEME CAME FROM: "upload" (somebody picked it in the web app),
    # "archive" (a bulk zip import) or "telegram" (posted in a watched chat).
    #
    # NULL means "stored before this was recorded", and it stays NULL rather
    # than being guessed at. The archive import and the manual uploads were
    # both made by the same account, and the deduplication pass keeps the
    # LOWEST id - the copy that arrived first - so the survivors of a picture
    # that was both uploaded and later in a zip are the manual ones. A backfill
    # would therefore have labelled a mixture confidently and wrongly, which is
    # worse than an honest gap: a badge that is sometimes a lie is one nobody
    # can use.
    source = Column(String(20), nullable=True, index=True)

    # SHA256 of the DECODED PIXELS, and it is a different question.
    #
    # 706 memes had 706 distinct content hashes and **145 distinct pixel
    # hashes**: the same picture, imported repeatedly, differing by four or
    # five bytes of metadata. A file hash cannot see that, and every re-import
    # therefore added the whole library again. Measured, not guessed.
    #
    # NOT unique at the database level, deliberately: a duplicate must be
    # ingestible and then merged, so that an import of 600 files reports what
    # it folded rather than failing on row 2. NULL means "computed before this
    # column existed" - the backfill fills those in.
    pixel_hash = Column(String(64), nullable=True, index=True)
    
    # OCR content - AND whatever a person has since written over it.
    #
    # ONE field, not two. A separate "description" beside it would mean two
    # boxes to fill, two things to search and two answers to the question "what
    # does this meme say"; and the thing a person actually wants to do is
    # correct the words that are already nearly right, not write a second
    # opinion underneath them: OCR of a meme is often nearly right, and
    # nearly right is what a search fails on.
    ocr_text = Column(Text, nullable=True)
    # WHICH LANGUAGE THOSE WORDS ARE IN, by script: ru, en, both, or "" for
    # none (hmedia#132, app/text_lang.py). Derived, never typed: the `set`
    # listener at the bottom of this file keeps it with `ocr_text`.
    text_lang = Column(String(5), nullable=True)

    # WHAT THIS IS, as opposed to what is WRITTEN ON IT (4.8.0).
    #
    # The comment above argues against a second box, and it is still right
    # about what it was arguing against: two boxes for the same question. This
    # is a different question, and the proof is what happened to the other
    # three profiles - a photo has no words on it, so "what does it say"
    # is the wrong question there and the box had to be relabelled
    # "Description" to mean anything at all. Relabelling one field to mean two
    # things on different deployments is how a search stops being able to tell
    # them apart.
    #
    # So: `ocr_text` is what the picture SAYS (a machine read it, a person may
    # have corrected it) and `description` is what it IS (a person wrote it,
    # or accepted the model's words). Both are indexed, because somebody
    # typing "birthday" neither knows nor cares which one holds it.
    #
    # It is also where TELEGRAM TEXT lands: a caption under a meme, or a
    # message posted after it, is somebody saying what the thing is - and
    # until 4.8.0 both were dropped on the floor.
    description = Column(Text, nullable=True)

    # WHO WROTE THAT TEXT: "ocr" (tesseract, at upload) or "human" (somebody
    # corrected it). NULL means the question was never asked - every row stored
    # before this column existed - and it stays NULL rather than being guessed
    # at, because a badge that is sometimes a lie is one nobody can use.
    #
    # It is not decoration. It is the guard on every machine writer:
    # `admin.py`'s duplicate merge copies the loser's OCR onto the keeper, so
    # without this a hand-corrected caption is silently replaced by tesseract's
    # version of the same picture on the day somebody presses "find
    # duplicates". A machine may write over a machine; nothing may write over a
    # person.
    text_source = Column(String(10), nullable=True)

    # A FAVOURITE. Two ways in, and they are deliberately the same flag:
    # somebody reacted to it in the Telegram channel, or somebody pressed the
    # heart here. There is no "liked by" and no count - the family is a handful
    # of people and a meme either got a reaction or it did not, so a tally
    # would be a number nobody acts on and a per-person list would be a
    # popularity contest in a household archive.
    #
    # NOT derived from the reactions table on read. The channel is not the only
    # source (the heart in the app is the other), reactions can be retracted
    # while the family's judgement that a meme is good does not evaporate with
    # them, and a JOIN on every page of the timeline to answer "is this one
    # good" is the shape docs/operations.md, "Scaling" exists to avoid.
    is_favorite = Column(Boolean, default=False, server_default="0", nullable=False)

    # WHICH SHELF THIS IS ON, inside the one library (docs/architecture.md):
    # one of the profile's `labels` (`art`, `food` on photos) or NULL. One
    # value, not a list: hmart and hmfood were two apps and nothing was ever
    # in both, and a single column is a plain indexed filter. The deployment
    # validates the word; the column only stores it.
    label = Column(String(16), nullable=True, index=True)

    # WHERE IN TELEGRAM THIS CAME FROM, when it came from Telegram at all.
    #
    # Recorded because a reaction update names a message, not a picture: the
    # bot is told "message 4821 in chat -100… now has two hearts" and nothing
    # else, so without this pair there is no way back from the reaction to the
    # meme. NULL for everything uploaded, created or imported from a zip, which
    # is most of the archive.
    tg_chat_id = Column(BigInteger, nullable=True)
    tg_message_id = Column(BigInteger, nullable=True)

    # Hidden: still in the archive, still on disk, out of the feed.
    #
    # It is NOT a soft delete. An admin sees a hidden meme, marked as hidden,
    # and can put it back; everybody else gets a 404 from every route that
    # could reach it - list, random, search, the file and the thumbnail alike,
    # because hiding something from the grid and leaving it readable by id is
    # not hiding it. The moderation case is a picture that should not be in the
    # family feed and should not be destroyed either.
    is_hidden = Column(Boolean, default=False, server_default="0", nullable=False)

    # ONE ITEM FROM SEVERAL FILES (hmedia#186, app/live.py). A Live Photo's
    # motion and an edit's original are companions: `companion_of` is the
    # primary's id and `companion_role` `motion` or `original`, and no listing,
    # search or detail shows a companion (api/memes.visible_only). The primary
    # names its parts so a grid draws the LIVE mark without a join. `live_id`
    # is Apple's content identifier, what a still and its movie share.
    live_id = Column(String(64), nullable=True)
    companion_of = Column(Integer, nullable=True)
    companion_role = Column(String(16), nullable=True)
    motion_id = Column(Integer, nullable=True)
    original_id = Column(Integer, nullable=True)

    # IN THE BIN (contract 1.66 §17, app/api/photo_sync.py): a delete a device saw, hidden from
    # everyone for 30 days and then removed for good. Every listing adds `binned_at IS NULL`
    # (memes.visible_only), so a restore brings the item back as it was, same uri.
    binned_at = Column(DateTime, nullable=True)

    # CORRECTED (hmedia#289, app/corrections.py): sha256 of the corrected picture, a lossless PNG
    # composed from the original and every accepted `Correction`. A file, not a companion row:
    # `content_hash` is unique and companions take part in dedupe and phone sync, so a row would
    # leak into both. NULL: nothing accepted, the original is what is shown.
    corrected_hash = Column(String(64), nullable=True)

    # What is IN the picture, as a 512-float CLIP vector (app/recognition.py).
    # NULL means "not embedded" - the models were absent when it was uploaded,
    # or embedding failed - and that is a normal state, not an error: the
    # backfill in tools/ picks them up later.
    embedding = Column(LargeBinary, nullable=True)
    # WHICH MODEL made `embedding` (contract 1.6, spec.md §10: "a vector carries
    # the model id it was made with"). Two models' vectors share neither a
    # dimension nor a space, so search and similarity read only rows whose id is
    # the active one, and changing `ai/embed.image` re-embeds the rest
    # (app/reembed.py). Every write of `embedding` writes this with it. NULL
    # exactly where `embedding` is NULL; rows that predate the column were
    # backfilled to `clip-vit-b32` in the migration.
    embedding_model = Column(String(40), nullable=True)
    
    # STILL TO BE READ (app/readlater.py): JSON while the words and scaled copies of a new item
    # wait for the background loop, NULL once done and on every item stored before it existed.
    read_later = Column(Text, nullable=True)

    # WHICH FACE MODEL scanned this picture (app/faces.py). NULL = never
    # scanned, which is the work list of the nightly pass; a different id =
    # scanned by a model whose vectors no longer compare, so scanned again.
    # Set even when no face was found: "looked, nobody there" is a result.
    faces_model = Column(String(40), nullable=True)

    # HOW LONG THE CLIP IS, in whole seconds. NULL for a picture, and NULL for
    # a video stored before this existed - `tools/backfill_duration.py` fills
    # those in. `ffprobe` already reads it at upload (`media.probe`) and it was
    # being thrown away; on a phone a `0:07` in the corner is the difference
    # between tapping and not.
    duration_s = Column(Integer, nullable=True)

    # WHO CHOSE THE DATE AND THE PLACE (contract 1.56, app/metadata.py): a person
    # (the bulk date, a place typed in the edit) or a machine. A sender's
    # `overwrite` replaces only a machine's value unless it also says
    # `overwrite_manual`. False on everything edited before 6.52.0: unrecorded.
    date_by_hand = Column(Boolean, default=False, server_default="0", nullable=False)
    place_by_hand = Column(Boolean, default=False, server_default="0", nullable=False)
    # THE FILE'S OWN POINT (hmedia#276): the EXIF or ISO 6709 coordinates the
    # place key was snapped from, and that key. Machine-written once, beside
    # the place; the map draws it while the place is still that key and not a
    # person's, so a shop is a shop and not the city's centre.
    gps_lat = Column(Float, nullable=True)
    gps_lon = Column(Float, nullable=True)
    gps_place = Column(String(64), nullable=True)
    # What the last overwrite replaced, as JSON, for the undo of its receipt
    # (`DELETE resolve?restore=1`). NULL: nothing to restore.
    replaced = Column(Text, nullable=True)

    # Timestamps
    file_created_at = Column(DateTime(timezone=True), nullable=True)  # EXIF date
    uploaded_at = Column(DateTime(timezone=True), server_default=func.now())
    
    # Foreign keys
    uploader_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    
    # Relationships
    uploader = relationship("User", back_populates="memes")
    # Who is in it. Empty on every profile but `photos`, which is why it costs
    # nothing to carry here rather than in a second model - the same reason
    # `attrs` lives on this table.
    people = relationship("Person", secondary=meme_person, back_populates="memes")
    
    # Indexes for performance
    __table_args__ = (
        Index('ix_memes_uploaded_at', 'uploaded_at'),
        Index('ix_memes_file_created_at', 'file_created_at'),
        Index('ix_memes_uploader_id', 'uploader_id'),
        # Every listing route filters on it for a non-admin, so it is in the
        # WHERE clause of the app's most-run query.
        Index('ix_memes_is_hidden', 'is_hidden'),
        Index('ix_memes_is_favorite', 'is_favorite'),
        Index('ix_memes_companion_of', 'companion_of'),
        Index('ix_memes_live_id', 'live_id'),
        # The lookup the reaction reconciliation makes, once per reaction per
        # day. Composite, because a message id is only unique within its chat.
        Index('ix_memes_tg_message', 'tg_chat_id', 'tg_message_id'),
        {'sqlite_autoincrement': True},
    )


class Person(Base):
    """Somebody who appears in the archive.

    NOT A TAG WITH A NAME IN IT, and the difference is the whole feature. A tag
    is a word; a person has a name that can be spelled two ways, a life with
    dates in it, and an identity that exists outside this app. Storing "Наташа"
    as a tag means the archive cannot tell one Наташа from another, cannot know
    she is also `Natasha` on a photo somebody else labelled, and has
    nowhere to put the fact that she is the same person the family tree calls
    `I0042`.

    **OWN PEOPLE SET, FEDERATION-READY FROM THE FIRST ROW** - the operator's
    decision, and the two halves are not in tension. hmfoto grows its own
    people: it must work with nothing else installed, on somebody else's box,
    with no family tree anywhere. `federated_uri` is the whole of the coupling
    - one nullable string naming the same human somewhere else.

    **A URI, not a foreign key and not an id.** A foreign key needs the other
    database; an id needs to know whose. A URI carries its own authority, so
    `https://hmtree.example/api/person/42` and a row in a spreadsheet are the
    same kind of statement, and an app nobody has written yet can be pointed at
    without changing this column. hmkit `blocks/federation.md`: loose coupling
    only, and the contract generic enough that another app plugs in.

    **`label` is a CACHE and is allowed to be stale.** A federated name is
    fetched once and written down, because the alternative is a screen that
    cannot draw a caption while the other app is down - which is most of what
    "hard dependency" means in practice. It is refreshed when somebody asks,
    never on the request path.
    """
    __tablename__ = "people"

    id = Column(Integer, primary_key=True, index=True)
    # The name as this archive says it. NOT unique: two people genuinely share
    # a name, and refusing the second is worse than showing two rows.
    name = Column(String(120), nullable=False, index=True)
    # Other spellings, one per line. `Наташа` / `Natasha` / `Nataly` are one
    # person and a search for any of them has to find her - the same problem
    # hmtrip solved for a passenger printed as `Mr JOHN SAMPLE`.
    aliases = Column(Text, nullable=True)
    note = Column(Text, nullable=True)

    # The federation contract, and deliberately only these two columns.
    federated_uri = Column(String(500), nullable=True, unique=True, index=True)
    label = Column(String(200), nullable=True)          # cached, may be stale
    label_checked_at = Column(DateTime(timezone=True), nullable=True)

    # A face this person can be recognised by, when detection exists. Stored
    # as a blob like the meme embeddings rather than a column per dimension,
    # and NULLABLE - a person named by hand and never detected is the normal
    # case, not a broken row.
    face_embedding = Column(LargeBinary, nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    # The face shown for this person in the People menu. Picked by a person
    # when they choose one, else the best-scored face the machine found.
    cover_face_id = Column(Integer, nullable=True)
    # Off the People menu and not suggested again (a stranger in the
    # background, a face on a poster). Their faces stay, assigned, so the
    # nightly pass does not rebuild them as a new unnamed person.
    is_hidden = Column(Boolean, default=False, server_default="0", nullable=False)

    memes = relationship("Meme", secondary=meme_person, back_populates="people")

    # NO `__table_args__` INDEX ON `name`. `index=True` on the column already
    # creates one, and SQLAlchemy auto-names it `ix_people_name` - which is the
    # name a hand-written `Index(...)` would take too, so declaring both fails
    # `create_all` with "index ix_people_name already exists". That is not a
    # warning: a FRESH deployment cannot start, while an existing one is fine
    # because its tables are already there. The failure only appears on the
    # install nobody is watching.


class TelegramReaction(Base):
    """What the channel thought of a message.

    **A bot cannot ASK Telegram about reactions.** There is no method for it -
    no `getMessageReactions`, nothing on `getChat`. The Bot API only *pushes*
    `message_reaction` and `message_reaction_count` updates, and only to a bot
    that is an administrator of the chat and has asked for those update types
    in `allowed_updates`. So this table is the only record there is, it starts
    empty, and **a reaction to a message posted before the bot was listening is
    invisible for good**. That is a property of the platform, not something a
    backfill can repair later.

    Kept as its own table rather than a counter on `Meme`, because the two
    facts arrive independently and in either order: a reaction can land before
    the picture has finished being ingested, and on a message this archive
    never took a copy of at all. Rows with no meme behind them are normal and
    are kept - the picture may yet arrive.
    """
    __tablename__ = "telegram_reactions"

    id = Column(Integer, primary_key=True, index=True)
    chat_id = Column(BigInteger, nullable=False)
    message_id = Column(BigInteger, nullable=False)
    # How many, at the last update we were sent. Zero is meaningful: it is a
    # reaction being TAKEN BACK, and it is why this is a count rather than a
    # flag - so the reconciliation can tell "never reacted to" from "somebody
    # changed their mind".
    count = Column(Integer, nullable=False, default=0)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(),
                        onupdate=func.now())

    __table_args__ = (
        Index('ix_tgreaction_message', 'chat_id', 'message_id', unique=True),
    )


class PluginConfig(Base):
    __tablename__ = "plugin_configs"
    
    id = Column(Integer, primary_key=True, index=True)
    plugin_name = Column(String(100), unique=True, index=True, nullable=False)
    is_enabled = Column(Boolean, default=False)
    config_data = Column(Text, nullable=True)  # JSON string
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())


class Translation(Base):
    __tablename__ = "translations"
    
    id = Column(Integer, primary_key=True, index=True)
    locale = Column(String(10), unique=True, index=True, nullable=False)
    filename = Column(String(255), nullable=False)
    data = Column(Text, nullable=False)  # JSON key-value pairs
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class UserPreference(Base):
    __tablename__ = "user_preferences"
    
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), unique=True, nullable=False)
    interface_locale = Column(String(10), default="en")
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

class TelegramChat(Base):
    """Every chat the bot has heard from, and whether it may file into the archive.

    **The list of chats lives here rather than in the plugin's config file, and
    approval is opt-in.** It used to be `allowed_chat_ids` in `telegram.json`,
    where **empty meant "any chat"** — and a bot username is public, so anybody
    could add `@hmemology_bot` to their own group and have their pictures filed
    into this family's archive. Nothing is ingested now until an admin has
    approved the chat by id.

    It is also what makes onboarding possible: the bot cannot ask Telegram
    "which channels am I in" (there is no such call), so the only way to learn a
    channel's id is to **receive an update from it**. A row appears here the
    first time anything is posted, approved or not, and the administration page
    offers it for confirmation with its title. That is why `approved` defaults
    to false rather than the row not existing: an unapproved chat is a fact
    worth showing, not an error.
    """
    __tablename__ = "telegram_chats"

    id = Column(Integer, primary_key=True, index=True)
    # Telegram chat ids are 64-bit and NEGATIVE for groups and channels
    # (a supergroup looks like -1001234567890), so this is BigInteger and the
    # sign is meaningful. Stored as the identity, not as a name: a channel can
    # be renamed and keeps its id.
    chat_id = Column(BigInteger, unique=True, index=True, nullable=False)
    title = Column(String(255), nullable=True)
    # "private" | "group" | "supergroup" | "channel"
    kind = Column(String(20), nullable=True)
    approved = Column(Boolean, default=False, server_default="0", nullable=False)
    # How it came to be approved: NULL for an admin pressing the button, or a
    # sentence naming the group whose membership earned it. Recorded rather
    # than merely allowed, because a chat that approved ITSELF and does not say
    # so is a row an admin cannot audit - and the whole point of the approval
    # list is that somebody can look at it and recognise every entry.
    approved_via = Column(String(160), nullable=True)
    # Counted so the page can say "3 posts seen" - the difference between a
    # channel the bot is in and one it is merely configured for.
    seen_count = Column(Integer, default=0, server_default="0", nullable=False)
    first_seen_at = Column(DateTime(timezone=True), server_default=func.now())
    last_seen_at = Column(DateTime(timezone=True), nullable=True)
    approved_at = Column(DateTime(timezone=True), nullable=True)


class PluginValue(Base):
    """One plugin value the household's admin set in the app's menu under Plugins (contract 2.12,
    hmkit blocks/plugins.md): the Telegram token and its off switch, the Imgflip login.

    The app's own row and not an HMC setting: the code that uses a value is the code that can tell
    whether it is right. A secret is stored sealed (`app/pluginvalues.py`), so a copy of the volume
    alone does not open it; nothing reads one back out to a page."""
    __tablename__ = "plugin_values"

    key = Column(String(80), primary_key=True)
    value = Column(Text, nullable=False)
    at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class Report(Base):
    """Something a reader wants an admin to look at, about one meme.

    One free-text field and nothing else. A report form with a category picker
    asks the reporter to diagnose the problem before they are allowed to
    describe it, and the commonest real report - "this is upside down", "this
    one is a duplicate", "please take this down" - fits none of the categories
    anybody would have thought to offer.

    The meme id is kept as a plain integer with no foreign key, on purpose: a
    report about a meme that is later deleted is still worth reading, and a
    cascade would remove exactly the reports that led to the deletion.
    """
    __tablename__ = "reports"

    id = Column(Integer, primary_key=True, index=True)
    meme_id = Column(Integer, nullable=True, index=True)
    # Denormalised so the inbox can still name the picture after it is gone.
    meme_filename = Column(String(255), nullable=True)
    body = Column(Text, nullable=False)
    reporter_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    reporter_name = Column(String(50), nullable=True)
    # open -> resolved. Not a workflow: an inbox needs exactly one bit, which
    # is whether anybody still has to look.
    resolved = Column(Boolean, default=False, server_default="0", nullable=False, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    resolved_at = Column(DateTime(timezone=True), nullable=True)


class Template(Base):
    """A background this household keeps, because nobody else will.

    Measured on 2026-08-31: Imgflip's free set is **100** templates and
    memegen's is **209**, and between them they carry **zero** with a Cyrillic
    name. Both are English-language US corpora. So for a Russian-speaking
    family there is no third party that will ever hold the templates they
    actually use, and a library they add to themselves is not a convenience -
    it is the only way those templates exist here at all.

    Anybody signed in may add one, and the person who added it or an admin may
    remove it - the same rule as a meme, for the same reason: the person who
    put the wrong thing in is the one who notices, and making them ask an admin
    is how a shared library fills up with things nobody meant to keep.
    """
    __tablename__ = "templates"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(120), nullable=False, index=True)
    # Free text, searched alongside the name: the words somebody would type
    # looking for this, which are often not in its title.
    keywords = Column(String(255), nullable=True)
    filename = Column(String(255), nullable=False)
    content_hash = Column(String(64), nullable=False, index=True, unique=True)
    width = Column(Integer, nullable=True)
    height = Column(Integer, nullable=True)
    added_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class AppSetting(Base):
    """Configuration a person sets in the app, as opposed to at deploy time.

    The AI provider lives here rather than in the environment because it is
    something an admin changes on a Tuesday - pointing the archive at the local
    model instead of a paid one is a decision, not a deployment. Environment
    variables stay the DEFAULT and this overrides them, so a fresh install
    behaves exactly as it did before anybody opens the page.

    A value whose key ends in `_key` is a secret: it is written, never read
    back over the API, and never logged. There is no encryption at rest here -
    the database is already the thing being protected, and pretending otherwise
    by encrypting one column with a key stored beside it would be theatre.
    """
    __tablename__ = "app_settings"

    id = Column(Integer, primary_key=True, index=True)
    key = Column(String(60), unique=True, index=True, nullable=False)
    value = Column(Text, nullable=True)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now(),
                        server_default=func.now())


class Job(Base):
    """A long-running piece of work, and what is known about it.

    hmkit's house default is "an asyncio worker plus a `jobs` table", and the
    table is the half that matters: a background task with no row is a thing
    the operator cannot see, cancel, or find out about after a restart. Every
    number the administration page shows comes from here.
    """
    __tablename__ = "jobs"

    id = Column(Integer, primary_key=True, index=True)
    kind = Column(String(40), nullable=False)          # "archive_import"
    # queued -> running -> done | failed | cancelled | interrupted
    #
    # `interrupted` is not `failed`: it means the process went away while this
    # was running, which is a different thing from the work going wrong and
    # needs a different answer from the operator. A job left saying "running"
    # by a restart is the lie that makes a jobs table useless.
    state = Column(String(20), nullable=False, default="queued", index=True)

    total = Column(Integer, nullable=False, default=0)
    processed = Column(Integer, nullable=False, default=0)
    succeeded = Column(Integer, nullable=False, default=0)
    duplicates = Column(Integer, nullable=False, default=0)
    failed = Column(Integer, nullable=False, default=0)
    skipped = Column(Integer, nullable=False, default=0)

    # The last thing that happened, in words, for the row in the UI.
    message = Column(Text, nullable=True)
    # Up to a few dozen reasons with counts - never one line per failure, or a
    # 30,000-file import with a systematic problem writes 30,000 rows of the
    # same sentence.
    errors = Column(Text, nullable=True)               # JSON {reason: count}
    params = Column(Text, nullable=True)               # JSON

    # Set by the operator; the worker checks it between entries. Cancelling
    # cannot interrupt the entry in flight, and should not: half a meme is
    # worse than one more meme.
    cancel_requested = Column(Boolean, default=False, server_default="0", nullable=False)

    created_at = Column(DateTime(timezone=True), server_default=func.now())
    started_at = Column(DateTime(timezone=True), nullable=True)
    finished_at = Column(DateTime(timezone=True), nullable=True)

    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)

    __table_args__ = (
        Index("ix_jobs_state_created", "state", "created_at"),
    )


class FeedEvent(Base):
    """One line of the contract 1.8 `events` feed (hmkit contract/spec.md
    §11, app/feed.py): an item added or removed, however it happened. HMC
    pulls it to turn a web or bot upload into a receipt, so this app needs no
    HMC address. The id is the cursor and is never reused (AUTOINCREMENT)."""
    __tablename__ = "feed_events"
    __table_args__ = {"sqlite_autoincrement": True}

    id = Column(Integer, primary_key=True)
    at = Column(Integer, nullable=False, index=True)    # unix seconds
    type = Column(String(10), nullable=False)           # added, removed
    sha256 = Column(String(64), nullable=True)
    uri = Column(String(255), nullable=False)
    label = Column(String(255), nullable=False)
    person = Column(String(255), nullable=False)
    via = Column(String(10), nullable=False)            # ui, bot, ingest


# `text_lang` follows `ocr_text` on every ORM write (upload, OCR, correction,
# AI extraction, a merge), so no write path has to remember it.
from sqlalchemy import event as _event  # noqa: E402
from app import text_lang as _text_lang  # noqa: E402


@_event.listens_for(Meme.ocr_text, "set")
def _ocr_text_set(target, value, _old, _initiator):
    target.text_lang = _text_lang.detect(value)


class Collection(Base):
    """An ordered set of items with chapter names: an album (hmedia#233,
    docs/architecture.md). Made in hmfoto or filed back by HMCrunchy
    through HMC's relay; a replace keeps the id, so the uri stays."""
    __tablename__ = "collections"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String(200), nullable=False)
    owner_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    # The device's own album id when a phone made it (contract 1.67 §17 Albums): a second create
    # with the same source by the same owner answers the album already here.
    source = Column(String(200), nullable=True)
    # Bumped by every replace: the ETag a republish sends back as If-Match.
    rev = Column(Integer, default=1, server_default="1", nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    entries = relationship("CollectionItem", order_by="CollectionItem.position",
                           cascade="all, delete-orphan", lazy="selectin")


class SyncLog(Base):
    """The revision log of contract §16 (docs/architecture.md): one
    row per carried item, replaced on every change, so `rev` is the next value
    of one app-wide counter and a delete stays as a tombstone. AUTOINCREMENT,
    because a plain rowid may reuse the top value after a delete and a client
    holding it would miss the change."""
    __tablename__ = "sync_log"
    __table_args__ = {"sqlite_autoincrement": True}

    rev = Column(Integer, primary_key=True)
    uri = Column(String(200), nullable=False, unique=True)
    deleted = Column(Boolean, nullable=False, default=False, server_default="0")
    at = Column(DateTime(timezone=True), server_default=func.now())


class IdempotentOp(Base):
    """An action's answer kept under its `Idempotency-Key` (contract §16
    Writes, app/idempotency.py): a phone that lost the answer and retries gets
    this one back, and the write is not done twice."""
    __tablename__ = "idempotent_ops"

    person_id = Column(Integer, primary_key=True)
    op_id = Column(String(200), primary_key=True)
    request_sha = Column(String(64), nullable=False)
    status = Column(Integer, nullable=False)
    headers = Column(Text, nullable=False)
    body = Column(LargeBinary, nullable=False)
    at = Column(DateTime(timezone=True), server_default=func.now(), index=True)


class CollectionItem(Base):
    """One item at one position; `chapter` names the chapter that starts here."""
    __tablename__ = "collection_items"

    collection_id = Column(Integer, ForeignKey("collections.id", ondelete="CASCADE"), primary_key=True)
    position = Column(Integer, primary_key=True)
    # No foreign key on the item, as Report: a deleted photo drops out of the
    # album when read (`may_see` filters it), the album itself stays.
    meme_id = Column(Integer, nullable=False, index=True)
    chapter = Column(String(200), nullable=True)


class Face(Base):
    """One face the machine found in one picture (app/faces.py, docs/architecture.md).

    `meme_person` says WHO is in a picture; this says WHERE and WITH WHAT
    VECTOR, and is the evidence a machine `meme_person` row is derived from.
    `person_id` NULL is a face waiting for the nightly pass to group it.

    `source` is the same guard `meme_person.source` keeps: `machine` may be
    moved by the next grouping, `human` (a person said "this is Anna", or
    "not Anna") never is. `rejected_person_id` remembers the "not Anna", or
    the next grouping puts the face straight back.
    """
    __tablename__ = "faces"

    id = Column(Integer, primary_key=True)
    meme_id = Column(Integer, ForeignKey("memes.id", ondelete="CASCADE"), nullable=False, index=True)
    person_id = Column(Integer, ForeignKey("people.id", ondelete="SET NULL"), nullable=True, index=True)
    source = Column(String(16), nullable=False, server_default="machine", default="machine")
    rejected_person_id = Column(Integer, nullable=True)
    # Fractions of the shown picture x 10000, as `meme_person`.
    x = Column(Integer, nullable=False)
    y = Column(Integer, nullable=False)
    w = Column(Integer, nullable=False)
    h = Column(Integer, nullable=False)
    landmarks = Column(Text, nullable=True)     # JSON, ten ints, same frame
    score = Column(Float, nullable=False)
    quality = Column(Float, nullable=False, default=0.0, server_default="0")
    embedding = Column(LargeBinary, nullable=False)
    model = Column(String(40), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class Correction(Base):
    """One defect the correction engine found in one picture (app/correction.py, hmedia#289).

    Box in px of the SHOWN picture (EXIF-transposed), as faces are fractions of it; `mask` is a
    PNG of the box, white where the correction may change pixels. `review` marks a region over a
    face: never accepted in bulk. `correctable` False is a finding with no method yet (glare
    found where the model is missing): proposed so a person sees it, never applied.
    """
    __tablename__ = "corrections"

    id = Column(Integer, primary_key=True)
    meme_id = Column(Integer, ForeignKey("memes.id", ondelete="CASCADE"), nullable=False, index=True)
    run_id = Column(Integer, nullable=True, index=True)          # the Job that proposed it
    kind = Column(String(16), nullable=False)                    # dust | scratch | glare
    x = Column(Integer, nullable=False)
    y = Column(Integer, nullable=False)
    w = Column(Integer, nullable=False)
    h = Column(Integer, nullable=False)
    mask = Column(LargeBinary, nullable=False)
    # Glare only: the model's filled box as PNG, made once by the job (app/inpaint.py) so accept
    # and preview need no model and give the same pixels every time.
    patch = Column(LargeBinary, nullable=True)
    confidence = Column(Float, nullable=False)
    correctable = Column(Boolean, nullable=False, default=True, server_default="1")
    review = Column(Boolean, nullable=False, default=False, server_default="0")
    # proposed -> accepted | rejected; accepted -> reverted
    state = Column(String(16), nullable=False, default="proposed", server_default="proposed", index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    decided_at = Column(DateTime(timezone=True), nullable=True)
    decided_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)


class DeviceDeleteRequest(Base):
    """Durable intent, independent of the deleted item and each device's cursor."""
    __tablename__ = "device_delete_requests"
    __table_args__ = {"sqlite_autoincrement": True}

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    uri = Column(String(255), nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    # `explicit`: the person's "delete here and on device"; `board`: an app delete while the
    # owner's sync board sent deletes to the device, recorded then and never later (§17).
    origin = Column(String(16), nullable=False, default="explicit", server_default="explicit")


class CorrectionVersion(Base):
    """One change of an item's corrected version, the devices' `GET versions` feed (contract
    1.70 §17 Corrections, app/api/photo_corrections.py). Written by `recompose` whenever
    `memes.corrected_hash` changes, whichever route changed it; `corrected` NULL is back to the
    original. The id is the cursor; the uri is kept so the feed reads without the item."""
    __tablename__ = "correction_versions"
    __table_args__ = {"sqlite_autoincrement": True}

    id = Column(Integer, primary_key=True)
    meme_id = Column(Integer, nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    uri = Column(String(255), nullable=False)
    sha256 = Column(String(64), nullable=False)
    corrected = Column(String(64), nullable=True)
    at = Column(DateTime, nullable=False, default=datetime.utcnow)


class PhotoBin(Base):
    """One device delete in the bin (contract 1.66 §17, app/api/photo_sync.py). The id is the
    `GET bin` cursor. Kept after the purge (`purged_at`), so a late restore answers `expired`
    rather than `not_binned`."""
    __tablename__ = "photo_bin"
    __table_args__ = {"sqlite_autoincrement": True}

    id = Column(Integer, primary_key=True)
    meme_id = Column(Integer, nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    binned = Column(DateTime, nullable=False)
    expires = Column(DateTime, nullable=False, index=True)
    device = Column(String(64), nullable=False)
    purged_at = Column(DateTime, nullable=True)
