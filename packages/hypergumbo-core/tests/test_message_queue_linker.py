# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for message queue linker."""

from pathlib import Path
from textwrap import dedent

import pytest

from hypergumbo_core.linkers.message_queue import (
    _scan_file,
    link_message_queues,
    message_queue_linker,
)
from hypergumbo_core.linkers.registry import LinkerContext
from hypergumbo_core.identity_schemes import STABLE_ID_PREFIX


class TestKafkaPatterns:
    """Tests for Kafka pattern detection."""

    def test_python_kafka_producer_send(self, tmp_path: Path):
        """Detect producer.send('topic', ...) pattern."""
        code = dedent('''
            from kafka import KafkaProducer
            producer = KafkaProducer()
            producer.send('user-events', value=b'hello')
        ''')
        file = tmp_path / "producer.py"
        file.write_text(code)
        patterns = _scan_file(file, code)
        assert len(patterns) == 1
        assert patterns[0].type == "publish"
        assert patterns[0].topic == "user-events"
        assert patterns[0].queue_type == "kafka"
        assert patterns[0].language == "python"

    def test_python_kafka_producer_produce(self, tmp_path: Path):
        """Detect producer.produce('topic', ...) pattern (confluent-kafka)."""
        code = dedent('''
            from confluent_kafka import Producer
            producer = Producer({'bootstrap.servers': 'localhost:9092'})
            producer.produce('order-events', key='key', value='value')
        ''')
        file = tmp_path / "producer.py"
        file.write_text(code)
        patterns = _scan_file(file, code)
        assert len(patterns) == 1
        assert patterns[0].type == "publish"
        assert patterns[0].topic == "order-events"
        assert patterns[0].queue_type == "kafka"

    def test_python_kafka_consumer_subscribe(self, tmp_path: Path):
        """Detect consumer.subscribe(['topic']) pattern."""
        code = dedent('''
            from kafka import KafkaConsumer
            consumer = KafkaConsumer()
            consumer.subscribe(['user-events'])
        ''')
        file = tmp_path / "consumer.py"
        file.write_text(code)
        patterns = _scan_file(file, code)
        assert len(patterns) == 1
        assert patterns[0].type == "subscribe"
        assert patterns[0].topic == "user-events"
        assert patterns[0].queue_type == "kafka"

    def test_js_kafka_producer(self, tmp_path: Path):
        """Detect JavaScript Kafka producer pattern."""
        code = dedent('''
            const { Kafka } = require('kafkajs');
            const producer = kafka.producer();
            await producer.send({
                topic: 'user-events',
                messages: [{ value: 'hello' }]
            });
        ''')
        file = tmp_path / "producer.js"
        file.write_text(code)
        patterns = _scan_file(file, code)
        assert len(patterns) == 1
        assert patterns[0].type == "publish"
        assert patterns[0].topic == "user-events"
        assert patterns[0].queue_type == "kafka"

    def test_js_kafka_consumer(self, tmp_path: Path):
        """Detect JavaScript Kafka consumer pattern."""
        code = dedent('''
            const { Kafka } = require('kafkajs');
            const consumer = kafka.consumer({ groupId: 'my-group' });
            await consumer.subscribe({ topic: 'user-events' });
        ''')
        file = tmp_path / "consumer.js"
        file.write_text(code)
        patterns = _scan_file(file, code)
        assert len(patterns) == 1
        assert patterns[0].type == "subscribe"
        assert patterns[0].topic == "user-events"
        assert patterns[0].queue_type == "kafka"

    def test_java_kafka_listener(self, tmp_path: Path):
        """Detect Java @KafkaListener annotation."""
        code = dedent('''
            @Component
            public class UserEventConsumer {
                @KafkaListener(topics = "user-events")
                public void listen(String message) {
                    System.out.println(message);
                }
            }
        ''')
        file = tmp_path / "UserEventConsumer.java"
        file.write_text(code)
        patterns = _scan_file(file, code)
        assert len(patterns) == 1
        assert patterns[0].type == "subscribe"
        assert patterns[0].topic == "user-events"
        assert patterns[0].queue_type == "kafka"
        assert patterns[0].language == "java"

    def test_java_kafka_template_send(self, tmp_path: Path):
        """Detect Java KafkaTemplate.send() pattern."""
        code = dedent('''
            @Service
            public class UserEventProducer {
                @Autowired
                private KafkaTemplate<String, String> kafkaTemplate;

                public void send() {
                    kafkaTemplate.send("user-events", "message");
                }
            }
        ''')
        file = tmp_path / "UserEventProducer.java"
        file.write_text(code)
        patterns = _scan_file(file, code)
        assert len(patterns) == 1
        assert patterns[0].type == "publish"
        assert patterns[0].topic == "user-events"
        assert patterns[0].queue_type == "kafka"


class TestRabbitMQPatterns:
    """Tests for RabbitMQ pattern detection."""

    def test_python_pika_publish(self, tmp_path: Path):
        """Detect channel.basic_publish(routing_key='queue') pattern."""
        code = dedent('''
            import pika
            connection = pika.BlockingConnection()
            channel = connection.channel()
            channel.basic_publish(exchange='', routing_key='task_queue', body='Hello')
        ''')
        file = tmp_path / "publisher.py"
        file.write_text(code)
        patterns = _scan_file(file, code)
        assert len(patterns) == 1
        assert patterns[0].type == "publish"
        assert patterns[0].topic == "task_queue"
        assert patterns[0].queue_type == "rabbitmq"

    def test_python_pika_consume_keyword(self, tmp_path: Path):
        """Detect channel.basic_consume(queue='queue') pattern."""
        code = dedent('''
            import pika
            connection = pika.BlockingConnection()
            channel = connection.channel()
            channel.basic_consume(queue='task_queue', on_message_callback=callback)
        ''')
        file = tmp_path / "consumer.py"
        file.write_text(code)
        patterns = _scan_file(file, code)
        assert len(patterns) == 1
        assert patterns[0].type == "subscribe"
        assert patterns[0].topic == "task_queue"
        assert patterns[0].queue_type == "rabbitmq"

    def test_python_pika_consume_positional(self, tmp_path: Path):
        """Detect channel.basic_consume('queue', callback) pattern."""
        code = dedent('''
            import pika
            channel.basic_consume('task_queue', callback)
        ''')
        file = tmp_path / "consumer.py"
        file.write_text(code)
        patterns = _scan_file(file, code)
        assert len(patterns) == 1
        assert patterns[0].type == "subscribe"
        assert patterns[0].topic == "task_queue"

    def test_js_amqplib_send_to_queue(self, tmp_path: Path):
        """Detect JavaScript channel.sendToQueue('queue') pattern."""
        code = dedent('''
            const amqp = require('amqplib');
            const conn = await amqp.connect('amqp://localhost');
            const channel = await conn.createChannel();
            channel.sendToQueue('task_queue', Buffer.from('Hello'));
        ''')
        file = tmp_path / "publisher.js"
        file.write_text(code)
        patterns = _scan_file(file, code)
        assert len(patterns) == 1
        assert patterns[0].type == "publish"
        assert patterns[0].topic == "task_queue"
        assert patterns[0].queue_type == "rabbitmq"

    def test_js_amqplib_consume(self, tmp_path: Path):
        """Detect JavaScript channel.consume('queue') pattern."""
        code = dedent('''
            const amqp = require('amqplib');
            const channel = await conn.createChannel();
            channel.consume('task_queue', (msg) => {
                console.log(msg.content.toString());
            });
        ''')
        file = tmp_path / "consumer.js"
        file.write_text(code)
        patterns = _scan_file(file, code)
        assert len(patterns) == 1
        assert patterns[0].type == "subscribe"
        assert patterns[0].topic == "task_queue"
        assert patterns[0].queue_type == "rabbitmq"


class TestSQSPatterns:
    """Tests for AWS SQS pattern detection."""

    def test_python_boto3_send_message(self, tmp_path: Path):
        """Detect sqs.send_message(QueueUrl='...') pattern."""
        code = dedent('''
            import boto3
            sqs = boto3.client('sqs')
            sqs.send_message(
                QueueUrl='https://sqs.us-east-1.amazonaws.com/123/my-queue',
                MessageBody='Hello'
            )
        ''')
        file = tmp_path / "producer.py"
        file.write_text(code)
        patterns = _scan_file(file, code)
        assert len(patterns) == 1
        assert patterns[0].type == "publish"
        assert "my-queue" in patterns[0].topic
        assert patterns[0].queue_type == "sqs"

    def test_python_boto3_receive_message(self, tmp_path: Path):
        """Detect sqs.receive_message(QueueUrl='...') pattern."""
        code = dedent('''
            import boto3
            sqs = boto3.client('sqs')
            response = sqs.receive_message(
                QueueUrl='https://sqs.us-east-1.amazonaws.com/123/my-queue'
            )
        ''')
        file = tmp_path / "consumer.py"
        file.write_text(code)
        patterns = _scan_file(file, code)
        assert len(patterns) == 1
        assert patterns[0].type == "subscribe"
        assert "my-queue" in patterns[0].topic
        assert patterns[0].queue_type == "sqs"

    def test_js_sqs_send_message(self, tmp_path: Path):
        """Detect JavaScript sqs.sendMessage() pattern."""
        code = dedent('''
            const AWS = require('aws-sdk');
            const sqs = new AWS.SQS();
            sqs.sendMessage({
                QueueUrl: 'https://sqs.us-east-1.amazonaws.com/123/my-queue',
                MessageBody: 'Hello'
            });
        ''')
        file = tmp_path / "producer.js"
        file.write_text(code)
        patterns = _scan_file(file, code)
        assert len(patterns) == 1
        assert patterns[0].type == "publish"
        assert "my-queue" in patterns[0].topic
        assert patterns[0].queue_type == "sqs"

    def test_js_sqs_receive_message(self, tmp_path: Path):
        """Detect JavaScript sqs.receiveMessage() pattern."""
        code = dedent('''
            const AWS = require('aws-sdk');
            const sqs = new AWS.SQS();
            sqs.receiveMessage({
                QueueUrl: 'https://sqs.us-east-1.amazonaws.com/123/my-queue'
            });
        ''')
        file = tmp_path / "consumer.js"
        file.write_text(code)
        patterns = _scan_file(file, code)
        assert len(patterns) == 1
        assert patterns[0].type == "subscribe"
        assert "my-queue" in patterns[0].topic
        assert patterns[0].queue_type == "sqs"


class TestRedisPubSubPatterns:
    """Tests for Redis Pub/Sub pattern detection."""

    def test_python_redis_publish(self, tmp_path: Path):
        """Detect redis.publish('channel', 'message') pattern."""
        code = dedent('''
            import redis
            r = redis.Redis()
            r.publish('notifications', 'Hello')
        ''')
        file = tmp_path / "publisher.py"
        file.write_text(code)
        patterns = _scan_file(file, code)
        assert len(patterns) == 1
        assert patterns[0].type == "publish"
        assert patterns[0].topic == "notifications"
        assert patterns[0].queue_type == "redis"

    def test_servlet_publish_not_redis(self, tmp_path: Path):
        """Servlet context .publish(context, home) must not be detected as Redis publish."""
        code = dedent('''
            new HudsonFailedToLoad(e).publish(context, _home);
            new HudsonIsLoading().publish(context, home);
        ''')
        file = tmp_path / "WebAppMain.java"
        file.write_text(code)
        patterns = _scan_file(file, code)
        publish_patterns = [p for p in patterns if p.type == "publish"]
        assert publish_patterns == []

    def test_python_redis_subscribe(self, tmp_path: Path):
        """Detect pubsub.subscribe('channel') pattern."""
        code = dedent('''
            import redis
            r = redis.Redis()
            pubsub = r.pubsub()
            pubsub.subscribe('notifications')
        ''')
        file = tmp_path / "subscriber.py"
        file.write_text(code)
        patterns = _scan_file(file, code)
        assert len(patterns) == 1
        assert patterns[0].type == "subscribe"
        assert patterns[0].topic == "notifications"
        assert patterns[0].queue_type == "redis"

    def test_python_redis_psubscribe(self, tmp_path: Path):
        """Detect pubsub.psubscribe('pattern*') for pattern subscriptions."""
        code = dedent('''
            import redis
            r = redis.Redis()
            pubsub = r.pubsub()
            pubsub.psubscribe('notifications:*')
        ''')
        file = tmp_path / "subscriber.py"
        file.write_text(code)
        patterns = _scan_file(file, code)
        assert len(patterns) == 1
        assert patterns[0].type == "subscribe"
        assert patterns[0].topic == "notifications:*"

    def test_js_redis_subscribe(self, tmp_path: Path):
        """Detect JavaScript redis.subscribe('channel') pattern."""
        code = dedent('''
            const Redis = require('ioredis');
            const client = new Redis();
            client.subscribe('notifications');
        ''')
        file = tmp_path / "subscriber.js"
        file.write_text(code)
        patterns = _scan_file(file, code)
        assert len(patterns) == 1
        assert patterns[0].type == "subscribe"
        assert patterns[0].topic == "notifications"
        assert patterns[0].queue_type == "redis"

    def test_js_redis_subscribe_generic_object(self, tmp_path: Path):
        """Detect generic .subscribe() for Redis in JS (not pubsub/redis/client prefix)."""
        # This tests the REDIS_SUBSCRIBE_JS_PATTERN when the specific pattern doesn't match
        code = dedent('''
            const subscriber = getRedisSubscriber();
            subscriber.subscribe('events');
        ''')
        file = tmp_path / "subscriber.js"
        file.write_text(code)
        patterns = _scan_file(file, code)
        assert len(patterns) == 1
        assert patterns[0].type == "subscribe"
        assert patterns[0].topic == "events"
        assert patterns[0].queue_type == "redis"


class TestVariableTopicPatterns:
    """Tests for variable-based topic detection."""

    def test_python_kafka_producer_with_variable(self, tmp_path: Path):
        """producer.produce(topic_var, ...) resolves a same-file string constant (WI-misod)."""
        code = dedent('''
            from confluent_kafka import Producer
            topic = "orders"
            producer.produce(topic, key='key', value='value')
        ''')
        file = tmp_path / "producer.py"
        file.write_text(code)
        patterns = _scan_file(file, code)
        assert len(patterns) == 1
        assert patterns[0].type == "publish"
        assert patterns[0].topic == "orders"
        assert patterns[0].topic_type == "constant"
        assert patterns[0].topic_identifier == "topic"
        assert patterns[0].queue_type == "kafka"

    def test_python_kafka_consumer_with_variable(self, tmp_path: Path):
        """Detect consumer.subscribe([topic_var]) pattern with variable."""
        code = dedent('''
            from kafka import KafkaConsumer
            EVENTS_TOPIC = "events"
            consumer.subscribe([EVENTS_TOPIC])
        ''')
        file = tmp_path / "consumer.py"
        file.write_text(code)
        patterns = _scan_file(file, code)
        assert len(patterns) == 1
        assert patterns[0].type == "subscribe"
        assert patterns[0].topic == "events"
        assert patterns[0].topic_type == "constant"
        assert patterns[0].topic_identifier == "EVENTS_TOPIC"

    def test_js_kafka_with_variable(self, tmp_path: Path):
        """Detect JavaScript Kafka with variable topic."""
        code = dedent('''
            const { Kafka } = require('kafkajs');
            const topicName = 'user-events';
            await producer.send({
                topic: topicName,
                messages: [{ value: 'hello' }]
            });
        ''')
        file = tmp_path / "producer.js"
        file.write_text(code)
        patterns = _scan_file(file, code)
        assert len(patterns) == 1
        assert patterns[0].topic == "user-events"
        assert patterns[0].topic_type == "constant"
        assert patterns[0].topic_identifier == "topicName"

    def test_java_kafka_template_with_variable(self, tmp_path: Path):
        """Detect Java KafkaTemplate.send(topicVar, ...) with variable."""
        code = dedent('''
            @Service
            public class Producer {
                private static final String TOPIC = "events";
                public void send() {
                    kafkaTemplate.send(TOPIC, message);
                }
            }
        ''')
        file = tmp_path / "Producer.java"
        file.write_text(code)
        patterns = _scan_file(file, code)
        assert len(patterns) == 1
        assert patterns[0].topic == "events"
        assert patterns[0].topic_type == "constant"
        assert patterns[0].topic_identifier == "TOPIC"

    def test_attribute_access_variable(self, tmp_path: Path):
        """Detect config.topic style attribute access."""
        code = dedent('''
            from confluent_kafka import Producer
            producer.produce(config.topic_name, value='msg')
        ''')
        file = tmp_path / "producer.py"
        file.write_text(code)
        patterns = _scan_file(file, code)
        assert len(patterns) == 1
        # A dotted reference is never resolved: labelled unresolved, and its
        # value is unknown rather than the identifier's text (WI-misod).
        assert patterns[0].topic == "config.topic_name"
        assert patterns[0].topic_type == "unresolved"
        assert patterns[0].topic_identifier == "config.topic_name"
        assert patterns[0].arg.value is None

    def test_literal_topic_type(self, tmp_path: Path):
        """Verify literal topics have topic_type='literal'."""
        code = dedent('''
            from kafka import KafkaProducer
            producer.send('user-events', value=b'hello')
        ''')
        file = tmp_path / "producer.py"
        file.write_text(code)
        patterns = _scan_file(file, code)
        assert len(patterns) == 1
        assert patterns[0].topic == "user-events"
        assert patterns[0].topic_type == "literal"
        assert patterns[0].topic_identifier is None

    def test_variable_linking_same_name(self, tmp_path: Path):
        """Same-named constants with the same value join on the VALUE (WI-misod)."""
        producer = tmp_path / "producer.py"
        producer.write_text(dedent('''
            from confluent_kafka import Producer
            TOPIC = "orders"
            producer.produce(TOPIC, value='order')
        '''))

        consumer = tmp_path / "consumer.py"
        consumer.write_text(dedent('''
            from kafka import KafkaConsumer
            TOPIC = "orders"
            consumer.subscribe([TOPIC])
        '''))

        result = link_message_queues(tmp_path)

        assert len(result.symbols) == 2
        assert len(result.edges) == 1
        # Both resolved to "orders": an exact value match, not a name heuristic
        assert result.edges[0].confidence == 0.9
        assert result.edges[0].evidence_type == "topic_match"
        assert result.edges[0].meta["topic_type"] == "constant"
        assert result.edges[0].meta["topic"] == "orders"

    def test_unresolved_identifiers_join_on_the_identifier(self, tmp_path: Path):
        """An imported (unresolvable) constant joins only an equal identifier."""
        producer = tmp_path / "producer.py"
        producer.write_text(dedent('''
            from settings import TOPIC
            producer.produce(TOPIC, value='order')
        '''))

        consumer = tmp_path / "consumer.py"
        consumer.write_text(dedent('''
            from settings import TOPIC
            consumer.subscribe([TOPIC])
            consumer.subscribe(["TOPIC"])
        '''))

        result = link_message_queues(tmp_path)

        assert len(result.edges) == 1
        edge = result.edges[0]
        assert edge.dst.startswith("python:consumer.py:3-3:")
        assert edge.confidence == 0.65
        assert edge.evidence_type == "variable_match"
        assert edge.meta["topic_type"] == "unresolved"
        assert edge.meta["topic"] is None
        assert edge.meta["topic_identifier"] == "TOPIC"
        assert "channel" not in edge.meta

    def test_cross_language_variable_linking(self, tmp_path: Path):
        """Cross-language variable topic linking has reduced confidence."""
        producer = tmp_path / "producer.py"
        producer.write_text(dedent('''
            from confluent_kafka import Producer
            EVENTS_TOPIC = "events"
            producer.produce(EVENTS_TOPIC, value='msg')
        '''))

        consumer = tmp_path / "Consumer.java"
        consumer.write_text(dedent('''
            @Component
            public class Consumer {
                private static final String EVENTS_TOPIC = "events";
                @KafkaListener(topics = EVENTS_TOPIC)
                public void listen(String msg) {}
            }
        '''))

        result = link_message_queues(tmp_path)

        assert len(result.edges) == 1
        # Both constants resolve to "events": value match, cross-language 0.9 - 0.1
        assert result.edges[0].confidence == 0.8
        assert result.edges[0].meta["topic_type"] == "constant"

    def test_symbol_has_topic_type_metadata(self, tmp_path: Path):
        """Symbols include topic_type in metadata."""
        file = tmp_path / "test.py"
        file.write_text("producer.produce(topic_var, value=b'msg')")

        result = link_message_queues(tmp_path)

        assert len(result.symbols) == 1
        symbol = result.symbols[0]
        assert symbol.meta["topic_type"] == "unresolved"
        assert symbol.meta["topic"] is None
        assert symbol.meta["topic_identifier"] == "topic_var"

    def test_constant_topic_joins_literal_subscriber(self, tmp_path: Path):
        """WI-misod repro: a constant-topic publish joins its literal-topic subscriber.

        Before WI-misod this test pinned the defect -- it asserted NO edge,
        because the subscriber's topic was stored as the identifier 'topic'.
        """
        producer = tmp_path / "producer.py"
        producer.write_text(dedent('''
            from kafka import KafkaProducer
            producer.send('orders', value=b'order')
        '''))

        consumer = tmp_path / "consumer.py"
        consumer.write_text(dedent('''
            from kafka import KafkaConsumer
            topic = "orders"
            consumer.subscribe([topic])
        '''))

        result = link_message_queues(tmp_path)

        assert len(result.edges) == 1
        assert result.edges[0].meta["topic"] == "orders"
        assert result.edges[0].meta["topic_type"] == "constant"
        assert result.edges[0].confidence == 0.9

    def test_item_repro_variable_publish_reaches_literal_subscriber(self, tmp_path: Path):
        """WI-misod filed repro: EVENTS_TOPIC = "orders" publish gets its edge."""
        (tmp_path / "pub.py").write_text(dedent('''
            EVENTS_TOPIC = "orders"
            producer.produce(EVENTS_TOPIC, msg)
            producer.produce("orders", msg)
        '''))
        (tmp_path / "sub.py").write_text('consumer.subscribe(["orders"])\n')

        result = link_message_queues(tmp_path)

        pubs = {s.id: s for s in result.symbols if s.meta["message_type"] == "publish"}
        constant_pub = next(s for s in pubs.values() if s.meta["topic_type"] == "constant")
        assert constant_pub.meta["topic"] == "orders"
        assert constant_pub.meta["topic_identifier"] == "EVENTS_TOPIC"
        assert sorted(e.src for e in result.edges) == sorted(pubs)
        assert {e.meta["topic_type"] for e in result.edges} == {"constant", "literal"}

    def test_same_line_publishers_keep_their_own_symbols(self, tmp_path: Path):
        """Two publishers on one line each source their own edge."""
        (tmp_path / "pub.py").write_text("producer.send('a', m); producer.send('b', m)\n")
        (tmp_path / "sub.py").write_text(
            "consumer.subscribe(['a'])\nconsumer.subscribe(['b'])\n"
        )

        result = link_message_queues(tmp_path)

        pairs = sorted(
            (e.src.split(":")[-2], e.dst.split(":")[-2]) for e in result.edges
        )
        assert pairs == [
            ("kafka.publish.a", "kafka.subscribe.a"),
            ("kafka.publish.b", "kafka.subscribe.b"),
        ]

    def test_identifier_text_does_not_join_an_equal_string(self, tmp_path: Path):
        """An unresolved identifier named `orders` is not the topic 'orders'."""
        (tmp_path / "pub.py").write_text("producer.produce(orders, msg)\n")
        (tmp_path / "sub.py").write_text('consumer.subscribe(["orders"])\n')

        result = link_message_queues(tmp_path)

        assert result.edges == []


class TestMessageQueueLinker:
    """Tests for the full linker integration."""

    def test_links_kafka_producer_to_consumer(self, tmp_path: Path):
        """Creates edges between Kafka producers and consumers."""
        producer = tmp_path / "producer.py"
        producer.write_text(dedent('''
            from kafka import KafkaProducer
            producer = KafkaProducer()
            producer.send('user-events', value=b'hello')
        '''))

        consumer = tmp_path / "consumer.py"
        consumer.write_text(dedent('''
            from kafka import KafkaConsumer
            consumer = KafkaConsumer()
            consumer.subscribe(['user-events'])
        '''))

        result = link_message_queues(tmp_path)

        assert len(result.symbols) == 2
        assert len(result.edges) == 1
        assert result.edges[0].edge_type == "event_publishes"
        assert result.edges[0].meta["topic"] == "user-events"
        assert result.edges[0].meta["queue_type"] == "kafka"

    def test_links_rabbitmq_publisher_to_consumer(self, tmp_path: Path):
        """Creates edges between RabbitMQ publishers and consumers."""
        publisher = tmp_path / "publisher.py"
        publisher.write_text(dedent('''
            import pika
            channel.basic_publish(exchange='', routing_key='task_queue', body='Hello')
        '''))

        consumer = tmp_path / "consumer.py"
        consumer.write_text(dedent('''
            import pika
            channel.basic_consume(queue='task_queue', on_message_callback=callback)
        '''))

        result = link_message_queues(tmp_path)

        assert len(result.symbols) == 2
        assert len(result.edges) == 1
        assert result.edges[0].meta["topic"] == "task_queue"
        assert result.edges[0].meta["queue_type"] == "rabbitmq"

    def test_cross_language_kafka_linking(self, tmp_path: Path):
        """Links Python producer to Java consumer."""
        producer = tmp_path / "producer.py"
        producer.write_text(dedent('''
            from kafka import KafkaProducer
            producer = KafkaProducer()
            producer.send('order-events', value=b'order')
        '''))

        consumer = tmp_path / "OrderConsumer.java"
        consumer.write_text(dedent('''
            @Component
            public class OrderConsumer {
                @KafkaListener(topics = "order-events")
                public void listen(String message) {
                    System.out.println(message);
                }
            }
        '''))

        result = link_message_queues(tmp_path)

        assert len(result.symbols) == 2
        assert len(result.edges) == 1
        assert result.edges[0].confidence == 0.8  # Cross-language confidence

    def test_no_edges_for_unmatched_topics(self, tmp_path: Path):
        """No edges created when topics don't match."""
        producer = tmp_path / "producer.py"
        producer.write_text(dedent('''
            from kafka import KafkaProducer
            producer = KafkaProducer()
            producer.send('user-events', value=b'hello')
        '''))

        consumer = tmp_path / "consumer.py"
        consumer.write_text(dedent('''
            from kafka import KafkaConsumer
            consumer = KafkaConsumer()
            consumer.subscribe(['order-events'])  # Different topic
        '''))

        result = link_message_queues(tmp_path)

        assert len(result.symbols) == 2
        assert len(result.edges) == 0

    def test_multiple_consumers_same_topic(self, tmp_path: Path):
        """One producer can link to multiple consumers."""
        producer = tmp_path / "producer.py"
        producer.write_text(dedent('''
            from kafka import KafkaProducer
            producer = KafkaProducer()
            producer.send('events', value=b'hello')
        '''))

        consumer1 = tmp_path / "consumer1.py"
        consumer1.write_text(dedent('''
            from kafka import KafkaConsumer
            consumer = KafkaConsumer()
            consumer.subscribe(['events'])
        '''))

        consumer2 = tmp_path / "consumer2.py"
        consumer2.write_text(dedent('''
            from kafka import KafkaConsumer
            consumer = KafkaConsumer()
            consumer.subscribe(['events'])
        '''))

        result = link_message_queues(tmp_path)

        assert len(result.symbols) == 3
        assert len(result.edges) == 2  # Producer links to both consumers

    def test_analysis_run_metadata(self, tmp_path: Path):
        """Analysis run includes proper metadata."""
        file = tmp_path / "test.py"
        file.write_text("producer.send('test', b'msg')")

        result = link_message_queues(tmp_path)

        assert result.run is not None
        assert result.run.pass_id == "message-queue-linker"
        assert result.run.files_analyzed >= 1
        assert result.run.duration_ms >= 0

    def test_symbol_metadata(self, tmp_path: Path):
        """Symbols have proper metadata for queue type and topic."""
        file = tmp_path / "test.py"
        file.write_text("producer.send('my-topic', b'msg')")

        result = link_message_queues(tmp_path)

        assert len(result.symbols) == 1
        symbol = result.symbols[0]
        assert symbol.kind == "function"
        assert (symbol.meta or {}).get("framework_role") == "mq_publisher"
        assert symbol.meta["queue_type"] == "kafka"
        assert symbol.meta["topic"] == "my-topic"
        # Phase 6 PR1 (INV-hunup): stable_id now uses the canonical
        # ``hgstableid<N>:<16hex>`` shape from ``make_protocol_stable_id``. The
        # queue_type and topic remain in ``meta`` for consumer access.
        from hypergumbo_core.analyze.base import make_protocol_stable_id
        assert symbol.stable_id == make_protocol_stable_id(
            "message_queue", "kafka", "publish", "my-topic"
        )
        assert symbol.stable_id.startswith(STABLE_ID_PREFIX)


class TestMessageQueueDataflowAnnotationsPreserved:
    """Regression tests for INV-forim.

    The message_queue linker sets access_mode="write" and
    access_mode="write" on its edges via Edge.create kwargs (dest_access_mode
    was removed, ADR-0038), then
    historically overwrote edge.meta with a dict that wiped both fields.
    These tests assert the annotations now persist through the linker.
    """

    def test_kafka_edge_has_access_mode_write(self, tmp_path: Path) -> None:
        producer = tmp_path / "producer.py"
        producer.write_text(dedent('''
            from kafka import KafkaProducer
            producer = KafkaProducer()
            producer.send('user-events', value=b'hello')
        '''))
        consumer = tmp_path / "consumer.py"
        consumer.write_text(dedent('''
            from kafka import KafkaConsumer
            consumer = KafkaConsumer()
            consumer.subscribe(['user-events'])
        '''))
        result = link_message_queues(tmp_path)
        assert len(result.edges) == 1
        edge = result.edges[0]
        assert edge.meta["access_mode"] == "write"
        assert edge.meta.get("dest_access_mode") is None
        # channel (from Edge.create kwarg) and topic (from meta dict) are
        # both present — they are different keys, preserved for downstream
        # consumers that may reference either name.
        assert edge.meta["channel"] == "user-events"
        assert edge.meta["topic"] == "user-events"


class TestMessageQueueLinkerRegistry:
    """Tests for the registry-based linker wrapper."""

    def test_message_queue_linker_wrapper(self, tmp_path: Path):
        """Registry wrapper delegates to link_message_queues correctly."""
        file = tmp_path / "test.py"
        file.write_text("producer.send('my-topic', b'msg')")

        ctx = LinkerContext(repo_root=tmp_path)
        result = message_queue_linker(ctx)

        assert len(result.symbols) == 1
        assert result.symbols[0].kind == "function"
        assert (result.symbols[0].meta or {}).get("framework_role") == "mq_publisher"
        assert result.run is not None


class TestTestFileGating:
    """linker-evidence-gating:F1 / WI-nitob: MQ pattern string literals living
    in TEST files must not synthesize publisher/subscriber symbols or phantom
    ``event_publishes`` edges. The linker previously scanned its own test
    fixtures and cross-linked 103 phantom edges across unrelated test files."""

    def test_mq_patterns_in_test_files_emit_nothing(self, tmp_path: Path):
        # The WI-nitob shape: a producer pattern in a test_*-named file and a
        # matching subscriber under a tests/ directory.
        producer = tmp_path / "test_producer.py"
        producer.write_text(dedent('''
            from confluent_kafka import Producer
            TOPIC = "orders"
            producer.produce(TOPIC, value='order')
        '''))
        tests_dir = tmp_path / "tests"
        tests_dir.mkdir()
        consumer = tests_dir / "consumer_checks.py"
        consumer.write_text(dedent('''
            from kafka import KafkaConsumer
            TOPIC = "orders"
            consumer.subscribe([TOPIC])
        '''))

        result = link_message_queues(tmp_path)

        assert result.symbols == []
        assert result.edges == []

    def test_mq_patterns_in_production_files_still_link(self, tmp_path: Path):
        # Control: the IDENTICAL patterns in production-named files DO link,
        # proving the gate is test-scoped, not a blanket disable.
        producer = tmp_path / "producer.py"
        producer.write_text(dedent('''
            from confluent_kafka import Producer
            TOPIC = "orders"
            producer.produce(TOPIC, value='order')
        '''))
        consumer = tmp_path / "consumer.py"
        consumer.write_text(dedent('''
            from kafka import KafkaConsumer
            TOPIC = "orders"
            consumer.subscribe([TOPIC])
        '''))

        result = link_message_queues(tmp_path)

        assert len(result.symbols) == 2
        assert len(result.edges) == 1


class TestJsTsPatternLanguageFollowsFileSuffix:
    """WI-komum: message_queue's ``_detect_language`` mapped ``.ts``/``.tsx`` to
    ``javascript``, and that value is the minted symbol's id slot and
    ``discovery_language``. It now follows ``js_ts_language_from_path``."""

    def test_pattern_language_by_suffix(self, tmp_path: Path) -> None:
        code = "await producer.send({ topic: 'orders', messages: [] });\n"
        for filename, expected in [
            ("pub.ts", "typescript"),
            ("pub.tsx", "typescript"),
            ("pub.js", "javascript"),
            ("pub.jsx", "javascript"),
        ]:
            file = tmp_path / filename
            file.write_text(code)
            patterns = _scan_file(file, code)
            assert [p.topic for p in patterns] == ["orders"]  # reach
            assert patterns[0].language == expected, filename

    def test_ts_publisher_symbol_end_to_end(self, tmp_path: Path) -> None:
        (tmp_path / "pub.ts").write_text(
            "await producer.send({ topic: 'orders', messages: [] });\n"
        )
        (tmp_path / "sub.ts").write_text(
            "await consumer.subscribe({ topic: 'orders' });\n"
        )
        result = link_message_queues(tmp_path)
        by_name = {Path(s.path).name: s for s in result.symbols}
        assert set(by_name) == {"pub.ts", "sub.ts"}
        for sym in by_name.values():
            assert sym.discovery_language == "typescript"
            assert sym.id.startswith("typescript:")
        # Both ends TypeScript: same-language literal match keeps 0.9.
        assert len(result.edges) == 1
        assert result.edges[0].confidence == 0.9


class TestReceiveForm:
    """How each subscriber says its message reaches a function."""

    @pytest.mark.parametrize("name, source, form", [
        ("a.py", "sqs.receive_message(QueueUrl='q')\n", "pull"),
        ("a.js", "sqs.receiveMessage({ QueueUrl: 'q' });\n", "pull"),
        ("A.java", '@KafkaListener(topics = "q")\nvoid on(String m) {}\n', "declared"),
        ("a.py", "channel.basic_consume(queue='q', on_message_callback=h)\n", "registered"),
        ("a.py", "channel.basic_consume('q', h)\n", "registered"),
        ("a.js", "channel.consume('q', h);\n", "registered"),
        ("a.py", "channel.basic_consume(h, queue='q', no_ack=True)\n", "registered"),
        ("a.py", "client.subscribe('q', handler=h)\n", "registered"),
        ("A.java", 'this.redisClient.subscribe("q", this::h);\n', "registered"),
        ("a.js", "subscriber .subscribe('q', h);\n", "registered"),
        # Any object may have a subscribe method.
        ("a.py", "bus.subscribe('q', handler=h)\n", "unresolved"),
        ("a.js", "client.store.subscribe('q', h);\n", "unresolved"),
        ("A.java", 'bus.subscribe("q", this::h);\n', "unresolved"),
        # A callback with nothing to read a message from.
        ("a.js", "client.subscribe('q', () => {});\n", "unresolved"),
        ("a.js", "client.subscribe('q', async function done () {});\n", "unresolved"),
        ("a.py", "channel.basic_consume('q', on_message_callback=h)\n", "registered"),
        ("a.py", "channel.basic_consume('q', consumer_callback=h)\n", "registered"),
        ("a.js", "client.subscribe('q', (message) => {});\n", "registered"),
        # The call takes no message handler, or names none.
        ("a.js", "consumer.subscribe({ topic: 'q' });\n", "unresolved"),
        ("a.js", "redis.subscribe('q');\nfor (const m of redis) {}\n", "unresolved"),
        ("a.py", "consumer.subscribe(['q'], on_assign=h)\n", "unresolved"),
        ("a.py", "consumer.subscribe(['q'], h)\n", "unresolved"),
        ("a.py", "channel.basic_consume(queue='q', on_cancel=h)\n", "unresolved"),
        ("a.py", "channel.basic_consume('q', on_cancel=h)\n", "unresolved"),
        ("A.java", 'bus.subscribe("q", m -> use(this::h));\n', "unresolved"),
        # What runs when the subscription is made.
        ("a.js", "client.subscribe('q', (err, count) => {});\n", "unresolved"),
        ("a.js", "client.subscribe('q', function (error) {});\n", "unresolved"),
        ("a.js", "const R = require('ioredis');\nr.subscribe('q', done);\n", "unresolved"),
        ("a.js", "import mqtt from 'mqtt';\nc.subscribe('q', done);\n", "unresolved"),
        # A topic by a constant's name, and by a variable's.
        ("a.py", "sqs.receive_message(QueueUrl=settings.ORDERS)\n", "pull"),
        ("a.py", "sqs.receive_message(QueueUrl=queue_url)\n", "unresolved"),
        ("a.py", "channel.basic_consume(queue=self.queue, on_message_callback=h)\n",
         "unresolved"),
    ])
    def test_the_form(self, tmp_path: Path, name: str, source: str, form: str) -> None:
        (tmp_path / name).write_text(source)
        (symbol,) = link_message_queues(tmp_path).symbols
        assert symbol.meta["receive_form"] == form

    def test_a_publisher_states_none(self, tmp_path: Path) -> None:
        (tmp_path / "a.py").write_text("producer.send('q', b'x')\n")
        (symbol,) = link_message_queues(tmp_path).symbols
        assert "receive_form" not in symbol.meta

    @pytest.mark.parametrize("body, form", [
        # Read further down the same block.
        ("    consumer.subscribe(['q'])\n\n    for m in consumer:\n        work(m)\n", "pull"),
        ("    self.consumer.subscribe(['q'])\n    while True:\n"
         "        m = self.consumer.poll(1.0)\n", "pull"),
        ("    p = r.pubsub()\n    p.subscribe('q')\n    for m in p.listen():\n        work(m)\n",
         "pull"),
        # Another consumer's messages.
        ("    consumer.subscribe(['q'])\n    for m in other.consumer:\n        work(m)\n",
         "unresolved"),
        # Read by a function defined below, after the block, or nowhere.
        ("    consumer.subscribe(['q'])\n    def loop():\n        consumer.poll()\n",
         "unresolved"),
        ("    if on:\n        consumer.subscribe(['q'])\n    consumer.poll()\n", "unresolved"),
        ("    consumer.subscribe(['q'])\n", "unresolved"),
        # Further down than is looked.
        ("    consumer.subscribe(['q'])\n" + "    step()\n" * 500 + "    consumer.poll()\n",
         "unresolved"),
        # No name to look for.
        ("    pubsub().subscribe('q')\n    pubsub().listen()\n", "unresolved"),
    ])
    def test_a_python_consumer_read_where_it_is_subscribed(
        self, tmp_path: Path, body: str, form: str,
    ) -> None:
        (tmp_path / "a.py").write_text("def loop():\n" + body)
        (symbol,) = link_message_queues(tmp_path).symbols
        assert symbol.meta["receive_form"] == form

    @pytest.mark.parametrize("handler, end, written", [
        ("h", 3, "h"), ("self.on_message", 3, "self.on_message"), ("lambda m: h(m)", 1, None),
    ])
    def test_a_registering_call_is_spanned_to_its_handler(
        self, tmp_path: Path, handler: str, end: int, written: str | None,
    ) -> None:
        (tmp_path / "a.py").write_text(
            f"channel.basic_consume(\n    queue='q',\n    on_message_callback={handler},\n)\n"
        )
        (symbol,) = link_message_queues(tmp_path).symbols
        assert (symbol.span.start_line, symbol.span.end_line) == (1, end)
        assert f":1-{end}:" in symbol.id
        assert symbol.meta.get("handler_argument") == written
